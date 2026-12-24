namespace App.Configuration;

public class AudioBackupOptions
{
    public const string SectionName = "AudioBackup";

    /// <summary>The yt-dlp service Lavalink falls back to (docker/ytdlp-audio). Empty = not deployed.</summary>
    public string BaseAddress { get; set; } = string.Empty;
}
