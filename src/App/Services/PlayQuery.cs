using System.Text.RegularExpressions;

namespace App.Services;

public static partial class PlayQuery
{
    /// <summary>
    /// Trims the query and adds <c>https://</c> to links pasted without a scheme
    /// (<c>youtube.com/watch?v=…</c>, <c>youtu.be/…</c>, <c>open.spotify.com/…</c>).
    /// Without it Lavalink gets them as a YouTube search, which finds nothing.
    /// </summary>
    public static string Normalize(string query)
    {
        var trimmed = query.Trim();
        return SchemelessLink().IsMatch(trimmed) ? "https://" + trimmed : trimmed;
    }

    // A host with a dot and a top-level domain, then a slash, and no spaces anywhere.
    [GeneratedRegex(@"^(?:[a-z0-9-]+\.)+[a-z]{2,}/\S*$", RegexOptions.IgnoreCase | RegexOptions.CultureInvariant)]
    private static partial Regex SchemelessLink();
}
