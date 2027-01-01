// Executes the LaunchBox plugin's import logic against a live ROMarr export.
//
//   launchbox_proof.exe <export.xml> [expected-import-count]
//
// The XML comes from /api/v1/frontend/export?format=launchbox on a real
// install; Import() is the plugin's own private method, reached by
// reflection because changing the plugin's surface for the sake of the
// proof would mean proving something else.

using System;
using System.IO;
using System.Linq;
using System.Net;
using System.Net.Http;
using System.Reflection;
using System.Threading;
using System.Threading.Tasks;
using Unbroken.LaunchBox.Plugins;
using Unbroken.LaunchBox.Plugins.Data;

namespace ROMarr.LaunchBoxProof
{
    internal static class Program
    {
        private static int _failures;

        private static void Check(string step, bool ok, string detail = "")
        {
            if (!ok) _failures++;
            Console.WriteLine($"  [{(ok ? "PASS" : "FAIL")}] {step}" +
                              (detail == "" ? "" : $" -- {detail}"));
        }

        private sealed class ExportHandler : HttpMessageHandler
        {
            protected override Task<HttpResponseMessage> SendAsync(HttpRequestMessage request,
                                                                    CancellationToken cancellationToken)
            {
                Check("fetch requests the LaunchBox export",
                      request.Method == HttpMethod.Get &&
                      request.RequestUri.AbsoluteUri == "https://romarr.example.test/api/v1/frontend/export?format=launchbox");
                Check("fetch keeps its API key in the request header",
                      request.Headers.GetValues("X-Api-Key").Single() == "fixture-marker");
                return Task.FromResult(new HttpResponseMessage(HttpStatusCode.OK)
                {
                    Content = new StringContent("<LaunchBox />")
                });
            }
        }

        private static void CheckFetch(Type settingsType, object settings)
        {
            var fetch = typeof(ROMarr.ROMarrSyncMenuItem).GetMethod(
                "Fetch", BindingFlags.NonPublic | BindingFlags.Static, null,
                new[] { typeof(HttpClient), settingsType }, null);
            using (var client = new HttpClient(new ExportHandler()))
            {
                var task = (Task<string>)fetch.Invoke(null, new[] { client, settings });
                Check("fetch returns the export body", task.GetAwaiter().GetResult() == "<LaunchBox />");
            }
        }

        private static void CheckMenuSync(string xml, int expected)
        {
            var plugin = new ROMarr.ROMarrSyncMenuItem();
            Check("the plugin appears only in the LaunchBox menu",
                  plugin.Caption == "Sync from ROMarr" && plugin.IconImage == null &&
                  plugin.ShowInLaunchBox && !plugin.ShowInBigBox && !plugin.AllowInBigBoxWhenLocked);

            var sync = typeof(ROMarr.ROMarrSyncMenuItem).GetMethod(
                "Sync", BindingFlags.NonPublic | BindingFlags.Static);
            var manager = new FakeDataManager();
            PluginHelper.DataManager = manager;
            string message = null;
            Action<string> showMessage = value => message = value;

            sync.Invoke(null, new object[] { null, showMessage });
            Check("missing configuration is explained without changing the library",
                  message != null && message.StartsWith("ROMarr is not configured yet.", StringComparison.Ordinal) &&
                  manager.Games.Count == 0 && manager.Saves == 0);

            sync.Invoke(null, new object[] { new Func<string>(() => throw new InvalidOperationException("export unavailable")), showMessage });
            Check("an export failure is surfaced without changing the library",
                  message == "ROMarr sync failed:\nexport unavailable" &&
                  manager.Games.Count == 0 && manager.Saves == 0);

            sync.Invoke(null, new object[] { new Func<string>(() => xml), showMessage });
            Check("a successful menu sync reports and saves the imported games",
                  message == $"ROMarr: added {expected} games." &&
                  manager.Games.Count == expected && manager.Saves == 1);
        }

        private static void CheckSettings()
        {
            var path = Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "romarr.json");
            var settingsType = typeof(ROMarr.ROMarrSyncMenuItem).Assembly.GetType("ROMarr.ROMarrSettings", true);
            var load = settingsType.GetMethod("Load", BindingFlags.Public | BindingFlags.Static);
            if (File.Exists(path))
                throw new InvalidOperationException("Run settings checks beside an isolated build with no romarr.json.");

            Check("missing settings returns no server", load.Invoke(null, null) == null);
            using (File.Open(path, FileMode.CreateNew)) { }
            try
            {
                var cases = new[]
                {
                    new { Json = "{\"url\":\"https://romarr.example.test\",\"apiKey\":\"fixture-marker\"}", Url = "https://romarr.example.test", Key = "fixture-marker" },
                    new { Json = "{\"url\":\"https://romarr.example.test\"}", Url = "https://romarr.example.test", Key = (string)null },
                    new { Json = "{\"apiKey\":\"fixture-marker\"}", Url = (string)null, Key = (string)null },
                    new { Json = "{\"url\":17}", Url = (string)null, Key = (string)null },
                    new { Json = "{\"url\"}", Url = (string)null, Key = (string)null },
                    new { Json = "{\"url\":\"https://romarr.example.test", Url = (string)null, Key = (string)null },
                };
                for (var index = 0; index < cases.Length; index++)
                {
                    var fixture = cases[index];
                    File.WriteAllText(path, fixture.Json);
                    var settings = load.Invoke(null, null);
                    var url = settings == null ? null : settingsType.GetProperty("Url").GetValue(settings) as string;
                    var key = settings == null ? null : settingsType.GetProperty("ApiKey").GetValue(settings) as string;
                    Check($"settings case {index + 1}", url == fixture.Url && key == fixture.Key);
                    if (index == 0 && settings != null) CheckFetch(settingsType, settings);
                }
            }
            finally
            {
                File.Delete(path);
            }
        }

        private static int Main(string[] args)
        {
            Console.WriteLine($"LaunchBox plugin proof -- {DateTime.UtcNow:s}Z");
            var xml = File.ReadAllText(args[0]);
            var manager = new FakeDataManager();
            PluginHelper.DataManager = manager;

            var plugin = new ROMarr.ROMarrSyncMenuItem();
            Check("the plugin implements ISystemMenuItemPlugin",
                  plugin is ISystemMenuItemPlugin);

            var import = typeof(ROMarr.ROMarrSyncMenuItem).GetMethod(
                "Import", BindingFlags.NonPublic | BindingFlags.Static);
            var added = (int)import.Invoke(null, new object[] { xml });
            Check("Import() adds games from the live export XML", added > 0,
                  $"{added} games, {manager.Platforms.Count} platforms auto-created");
            if (args.Length > 1)
            {
                Check("Import() adds only valid, unique games from the fixture",
                      int.TryParse(args[1], out var expected) && added == expected,
                      $"added {added}, expected {args[1]}");
            }
            Check("every game carries a path and a platform",
                  added > 0 && Array.TrueForAll(manager.GetAllGames(), g =>
                      !string.IsNullOrWhiteSpace(g.ApplicationPath) &&
                      !string.IsNullOrWhiteSpace(g.Platform)));
            Check("Save() was called once the import had something to keep",
                  manager.Saves == 1);

            var again = (int)import.Invoke(null, new object[] { xml });
            Check("a second import adds nothing (the dedupe the README promises)",
                  again == 0, $"library still {manager.Games.Count}");

            if (args.Length > 2 && args[2] == "verify-settings")
            {
                CheckSettings();
                CheckMenuSync(xml, added);
            }

            Console.WriteLine(_failures == 0
                ? "All LaunchBox proofs passed."
                : $"{_failures} proof(s) FAILED.");
            return _failures == 0 ? 0 : 1;
        }
    }
}
