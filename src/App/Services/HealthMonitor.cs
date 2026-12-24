using App.Configuration;
using Lavalink4NET;
using Lavalink4NET.Events;
using Lavalink4NET.Rest.Entities.Tracks;
using Microsoft.Extensions.Hosting;
using Microsoft.Extensions.Logging;
using Microsoft.Extensions.Options;

namespace App.Services;

public sealed record HealthCheckResult(DateTimeOffset At, bool Healthy, string Details);

/// <summary>
/// Watches the Lavalink connection and periodically checks that YouTube songs can still be found
/// and downloaded, reporting only when the state changes (broken → alert, fixed → all clear).
/// </summary>
public sealed class HealthMonitor : BackgroundService
{
    private const string ProbeSearch = "rick astley never gonna give you up";
    private const string ProbeVideo = "https://www.youtube.com/watch?v=dQw4w9WgXcQ";

    private readonly IAudioService _audioService;
    private readonly PlaybackProbe _probe;
    private readonly AlertService _alerts;
    private readonly AlertOptions _options;
    private readonly ILogger<HealthMonitor> _logger;
    private bool _connectionLost;
    private readonly HashSet<string> _broken = [];

    public HealthMonitor(IAudioService audioService, PlaybackProbe probe, AlertService alerts, IOptions<AlertOptions> options, ILogger<HealthMonitor> logger)
    {
        _audioService = audioService;
        _probe = probe;
        _alerts = alerts;
        _options = options.Value;
        _logger = logger;

        _audioService.ConnectionClosed += OnConnectionClosedAsync;
        _audioService.ConnectionReady += OnConnectionReadyAsync;
    }

    public HealthCheckResult? LastCheck { get; private set; }

    protected override async Task ExecuteAsync(CancellationToken stoppingToken)
    {
        if (_options.HealthCheckMinutes <= 0)
            return;

        try
        {
            await _audioService.WaitForReadyAsync(stoppingToken);
            // Let Lavalink warm up (plugins, PoToken service) before the first probe.
            await Task.Delay(TimeSpan.FromMinutes(1), stoppingToken);

            using var timer = new PeriodicTimer(TimeSpan.FromMinutes(_options.HealthCheckMinutes));
            do
            {
                await CheckYouTubeAsync(stoppingToken);
            }
            while (await timer.WaitForNextTickAsync(stoppingToken));
        }
        catch (OperationCanceledException) when (stoppingToken.IsCancellationRequested)
        {
        }
    }

    public async Task<HealthCheckResult> CheckYouTubeAsync(CancellationToken cancellationToken = default)
    {
        var search = CheckSearchAsync(cancellationToken);
        var plugin = _probe.CheckPluginAsync(cancellationToken);
        var backup = _probe.HasBackup ? _probe.CheckBackupAsync(cancellationToken) : Task.FromResult<string?>("not set up");
        await Task.WhenAll(search, plugin, backup);

        // Songs play as long as search and one of the two ways to get audio work.
        var healthy = search.Result is null && (plugin.Result is null || backup.Result is null);
        var details = $"Search: {search.Result ?? "OK"}\nAudio: {plugin.Result ?? "OK"}\nAudio backup (yt-dlp): {backup.Result ?? "OK"}";
        var result = new HealthCheckResult(DateTimeOffset.UtcNow, healthy, details);
        LastCheck = result;

        await ReportChangeAsync("youtube-health", !healthy, "YouTube is broken",
            $"Songs can't be played.\n\n{details}\n\nyt-dlp updates itself, so this may fix itself within a day. See docs/youtube-playback.md.",
            "YouTube is working again");

        if (_probe.HasBackup && healthy)
        {
            await ReportChangeAsync("youtube-plugin", plugin.Result is not null, "Songs are playing through the yt-dlp backup",
                $"Lavalink's YouTube plugin stopped working. Music still plays, but songs may start a few seconds later.\n\n{details}",
                "Lavalink's YouTube plugin is working again");
            await ReportChangeAsync("youtube-backup", backup.Result is not null, "The yt-dlp backup isn't working",
                $"Music still plays, but would stop if Lavalink's YouTube plugin broke too.\n\n{details}",
                "The yt-dlp backup is working again");
        }

        _logger.LogInformation("YouTube health check: {Healthy} ({Details})", healthy ? "OK" : "FAILED", details);
        return result;
    }

    private async Task<string?> CheckSearchAsync(CancellationToken cancellationToken)
    {
        try
        {
            using var timeout = CancellationTokenSource.CreateLinkedTokenSource(cancellationToken);
            timeout.CancelAfter(TimeSpan.FromSeconds(20));

            var search = await _audioService.Tracks.LoadTracksAsync(ProbeSearch, TrackSearchMode.YouTube, cancellationToken: timeout.Token);
            if (search.Count == 0)
                return Describe(search);

            var video = await _audioService.Tracks.LoadTracksAsync(ProbeVideo, TrackSearchMode.None, cancellationToken: timeout.Token);
            return video.Track is null ? $"video lookup {Describe(video)}" : null;
        }
        catch (Exception ex) when (ex is not OperationCanceledException || !cancellationToken.IsCancellationRequested)
        {
            return $"{ex.GetType().Name}: {ex.Message}";
        }
    }

    private async Task ReportChangeAsync(string key, bool broken, string title, string details, string resolvedTitle)
    {
        if (broken && _broken.Add(key))
            await _alerts.ReportAsync(key, title, details);
        else if (!broken && _broken.Remove(key))
            await _alerts.ReportAsync(key, resolvedTitle, LastCheck?.Details ?? string.Empty, resolved: true);
    }

    private static string Describe(TrackLoadResult result) => result.IsFailed
        ? $"failed — {result.Exception?.Cause ?? result.Exception?.Message ?? "unknown error"}"
        : result.Count == 0 ? "no results" : $"{result.Count} results";

    private async Task OnConnectionClosedAsync(object sender, ConnectionClosedEventArgs eventArgs)
    {
        if (_connectionLost)
            return;

        _connectionLost = true;
        await _alerts.ReportAsync("lavalink-connection", "Lost connection to Lavalink",
            $"Close status: {eventArgs.CloseStatus?.ToString() ?? "none"} {eventArgs.CloseStatusDescription}\n" +
            $"{eventArgs.Exception?.Message}\nReconnecting automatically; music is paused until it's back.");
    }

    private async Task OnConnectionReadyAsync(object sender, ConnectionReadyEventArgs eventArgs)
    {
        if (!_connectionLost)
            return;

        _connectionLost = false;
        await _alerts.ReportAsync("lavalink-connection", "Lavalink is back", "Reconnected to Lavalink.", resolved: true);
    }

    public override void Dispose()
    {
        _audioService.ConnectionClosed -= OnConnectionClosedAsync;
        _audioService.ConnectionReady -= OnConnectionReadyAsync;
        base.Dispose();
    }
}
