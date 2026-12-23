using System;
using System.Globalization;
using System.IO;
using System.Net.Http;

namespace ResourceMapLauncher
{
    internal static class LauncherEdition
    {
        public const string Id = "yueying-1.1.1.2";
        public const string BaseUrl = "http://127.0.0.1:8791";
        public static string Files => Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "程序文件");
        public static bool HasServiceFiles => File.Exists(Path.Combine(Files, "snapshot_server.py")) &&
            File.Exists(Path.Combine(Files, "capture_feedback.py"));

        // Local service traffic must stay on loopback, even on a redirect.
        public static HttpClient CreateClient(double timeoutSeconds) =>
            new HttpClient(new HttpClientHandler { UseProxy = false, AllowAutoRedirect = false })
            {
                Timeout = TimeSpan.FromSeconds(timeoutSeconds)
            };

        public static HttpRequestMessage Post(string path, int serverPid)
        {
            var request = new HttpRequestMessage(HttpMethod.Post, BaseUrl + path);
            request.Headers.Add("X-PetitPlanet-Action", "1");
            request.Headers.Add("X-PetitPlanet-Server-Pid", serverPid.ToString(CultureInfo.InvariantCulture));
            return request;
        }
    }
}
