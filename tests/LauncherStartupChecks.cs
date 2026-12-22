// Offline check for the built .NET Framework launcher. No windows, UAC,
// hotkey registration, service or game are involved.
using System;
using System.ComponentModel;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Threading;
using System.Windows;

internal static class LauncherStartupChecks
{
    private static void Require(bool ok, string label)
    {
        if (!ok) throw new InvalidOperationException(label);
    }

    private static MethodInfo Static(Type type, string name)
    {
        return type.GetMethod(name, BindingFlags.Static | BindingFlags.NonPublic);
    }

    private static void CheckChoice(Type permissions, bool elevated, bool handoff,
        MessageBoxResult answer, Func<bool> launch, string expected)
    {
        int asks = 0, attempts = 0;
        Func<MessageBoxResult> ask = () => { asks++; return answer; };
        Func<bool> restart = () => { attempts++; return launch(); };
        object result = Static(permissions, "Choose").Invoke(null,
            new object[] { elevated, handoff, ask, restart });
        Require(result.ToString() == expected, "Unexpected decision: " + result);
        Require(asks == (elevated || handoff ? 0 : 1), "Repeated prompt");
        Require(attempts == (asks == 1 && answer == MessageBoxResult.Yes ? 1 : 0),
                "Unexpected restart request");
    }

    private static void TestHandoff(Type app)
    {
        MethodInfo acquire = Static(app, "AcquireInstance");
        string name = "MapTests-" + Guid.NewGuid().ToString("N");
        using (var parent = new Mutex(true, name))
        using (var ready = new ManualResetEvent(false))
        {
            bool duplicate = true, accepted = false;
            var child = new Thread(() => {
                using (var next = new Mutex(false, name))
                {
                    duplicate = (bool)acquire.Invoke(null, new object[] { next, false });
                    ready.Set();
                    accepted = (bool)acquire.Invoke(null, new object[] { next, true });
                    if (accepted) next.ReleaseMutex();
                }
            });
            child.Start();
            Require(ready.WaitOne(3000), "Child did not run");
            parent.ReleaseMutex();
            Require(child.Join(3000) && !duplicate && accepted, "Single-instance handoff");
        }
    }

    [STAThread]
    public static void Main(string[] args)
    {
        var assembly = Assembly.LoadFrom(Path.GetFullPath(args[0]));
        var window = assembly.GetType("ResourceMapLauncher.MainWindow", true);
        Require(assembly.GetType("ResourceMapLauncher.StartupWarningWindow") == null &&
                window.GetMethod("ConfirmStartupWarning", BindingFlags.NonPublic | BindingFlags.Instance) == null,
                "Service startup should not have a timed confirmation dialog");
        var permissions = assembly.GetType("ResourceMapLauncher.StartupPermissions", true);
        CheckChoice(permissions, false, false, MessageBoxResult.No, () => true, "Ordinary");
        CheckChoice(permissions, true, false, MessageBoxResult.Yes, () => true, "Elevated");
        CheckChoice(permissions, true, true, MessageBoxResult.Yes, () => true, "Elevated");
        CheckChoice(permissions, false, true, MessageBoxResult.Yes, () => true, "Failed");
        CheckChoice(permissions, false, false, MessageBoxResult.Cancel, () => true, "Exit");
        CheckChoice(permissions, false, false, MessageBoxResult.Yes, () => true, "Restarted");
        CheckChoice(permissions, false, false, MessageBoxResult.Yes, () => false, "Failed");
        CheckChoice(permissions, false, false, MessageBoxResult.Yes,
                    () => { throw new Win32Exception(1223); }, "Cancelled");
        CheckChoice(permissions, false, false, MessageBoxResult.Yes,
                    () => { throw new Win32Exception(5); }, "Failed");
        var info = (ProcessStartInfo)Static(permissions, "RestartInfo").Invoke(null, null);
        Require(info.Verb == "runas" && info.UseShellExecute &&
                info.FileName == Process.GetCurrentProcess().MainModule.FileName &&
                info.WorkingDirectory == Path.GetDirectoryName(info.FileName) &&
                info.Arguments == "--permission-restart", "Restart target");
        TestHandoff(assembly.GetType("ResourceMapLauncher.App", true));
        var stamp = Static(assembly.GetType("ResourceMapLauncher.CodexWindow", true), "ViewVersion");
        var epoch = new DateTime(1970, 1, 1, 0, 0, 0, DateTimeKind.Utc);
        Require((string)stamp.Invoke(null, new object[] { DateTime.MinValue }) == "missing" &&
            (string)stamp.Invoke(null, new object[] { epoch.AddTicks(12345678901234567L) }) ==
            "12345678901234567", "Codex view stamp");
        var message = Static(assembly.GetType("ResourceMapLauncher.MainWindow", true), "HotkeyCaptureMessage");
        Func<int, string, string> feedback = (code, reason) =>
            (string)message.Invoke(null, new object[] { code, reason });
        Require(feedback(500, null).Contains("抓取失败") && feedback(200, null).Contains("抓取完成")
            && feedback(409, "service_changed").Contains("服务已更换")
            && feedback(409, "capture_in_progress").Contains("正在进行")
            && feedback(503, null).Contains("正在停止") && feedback(403, null).Contains("无法确认"),
            "Hotkey capture response");
        var probe = Static(assembly.GetType("ResourceMapLauncher.MainWindow", true), "CanWriteState");
        var scratch = Path.Combine(Path.GetTempPath(), "map-write-" + Guid.NewGuid().ToString("N"));
        Directory.CreateDirectory(scratch);
        var blocked = Path.Combine(scratch, "file");
        try
        {
            Require((bool)probe.Invoke(null, new object[] { scratch }), "Writable state");
            Require(Directory.GetFileSystemEntries(scratch).Length == 0, "Leftover probe");
            File.WriteAllText(blocked, "original");
            Require(!(bool)probe.Invoke(null, new object[] { blocked }), "Invalid state");
            Require(File.ReadAllText(blocked) == "original", "State overwritten");
        }
        finally { File.Delete(blocked); Directory.Delete(scratch); }
        Console.WriteLine("PASS startup choices, consent cancellation, handoff and writable state");
    }
}
