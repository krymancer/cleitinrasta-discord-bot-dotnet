using System.Net.Http.Headers;
using System.Net.Http.Json;
using App.Configuration;
using Lavalink4NET.Tracks;
using Microsoft.Extensions.Logging;
using Microsoft.Extensions.Options;

namespace App.Services;

/// <summary>
/// Checks that YouTube audio can really be downloaded, through each of the two ways Lavalink has:
/// its YouTube plugin, and the yt-dlp service it falls back to.
/// </summary>
public sealed class PlaybackProbe : IDisposable
{
    private const string ProbeVideoId = "dQw4w9WgXcQ";

    /// <summary>The first entry of <c>clients</c> in Lavalink's application.yml.</summary>
    private const string PluginClient = "VISIONOS";

    // YouTube gives about 1 in 10 visitor ids unusable URLs. The plugin gets a new one after each refusal.
    private const int PluginAttempts = 3;

    private readonly HttpClient _lavalink;
    private readonly HttpClient? _backup;
    private readonly ILogger<PlaybackProbe> _logger;

    public PlaybackProbe(IOptions<LavalinkOptions> lavalink, IOptions<AudioBackupOptions> backup, ILogger<PlaybackProbe> logger)
    {
        _logger = logger;

        _lavalink = new HttpClient { BaseAddress = new Uri(lavalink.Value.BaseAddress), Timeout = TimeSpan.FromSeconds(30) };
        _lavalink.DefaultRequestHeaders.Authorization = new AuthenticationHeaderValue(lavalink.Value.Passphrase);

        if (!string.IsNullOrWhiteSpace(backup.Value.BaseAddress))
            _backup = new HttpClient { BaseAddress = new Uri(backup.Value.BaseAddress), Timeout = TimeSpan.FromMinutes(2) };
    }

    public bool HasBackup => _backup is not null;

    /// <summary>Downloads a whole song through the plugin. Returns the error, or <c>null</c> if it worked.</summary>
    public async Task<string?> CheckPluginAsync(CancellationToken cancellationToken = default)
    {
        string? error = null;

        for (var attempt = 0; attempt < PluginAttempts; attempt++)
        {
            error = await RunAsync(async () =>
            {
                using var response = await _lavalink.GetAsync($"youtube/stream/{ProbeVideoId}?withClient={PluginClient}",
                    HttpCompletionOption.ResponseHeadersRead, cancellationToken);

                if (!response.IsSuccessStatusCode)
                    return $"{PluginClient} stream refused (HTTP {(int)response.StatusCode})";

                // Read to the end: YouTube's usual breakage is a stream that stops after a minute.
                await using var stream = await response.Content.ReadAsStreamAsync(cancellationToken);
                await stream.CopyToAsync(Stream.Null, cancellationToken);
                return null;
            }, cancellationToken);

            if (error is null)
                return null;
        }

        return error;
    }

    /// <summary>Makes the yt-dlp service download a song. Returns the error, or <c>null</c> if it worked.</summary>
    public Task<string?> CheckBackupAsync(CancellationToken cancellationToken = default) => RunAsync(async () =>
    {
        using var response = await _backup!.GetAsync("check", cancellationToken);
        var result = await response.Content.ReadFromJsonAsync<BackupCheck>(cancellationToken);
        return result?.Error;
    }, cancellationToken);

    /// <summary>
    /// Tells the yt-dlp service which song is next. It only downloads it if Lavalink needed the
    /// service recently, so that during a YouTube breakage songs still start right away.
    /// </summary>
    public async Task HintNextAsync(LavalinkTrack track, CancellationToken cancellationToken = default)
    {
        if (_backup is null || track.SourceName != "youtube" || track.IsLiveStream)
            return;

        var error = await RunAsync(async () =>
        {
            using var response = await _backup.PostAsync($"prefetch/{track.Identifier}", content: null, cancellationToken);
            return null;
        }, cancellationToken);

        if (error is not null)
            _logger.LogDebug("Could not hint the next song to the yt-dlp service: {Error}", error);
    }

    private static async Task<string?> RunAsync(Func<Task<string?>> action, CancellationToken cancellationToken)
    {
        try
        {
            return await action();
        }
        catch (Exception ex) when (!cancellationToken.IsCancellationRequested)
        {
            return ex.Message;
        }
    }

    public void Dispose()
    {
        _lavalink.Dispose();
        _backup?.Dispose();
    }

    private sealed record BackupCheck(string? Error);
}
