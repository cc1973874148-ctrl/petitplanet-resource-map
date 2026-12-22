using System;
using System.IO;
using System.Linq;
using System.Threading;
using System.Windows;

namespace ResourceMapLauncher
{
    public partial class App : Application
    {
        private Mutex? _instanceMutex;
        private bool _ownsInstance;

        public App()
        {
            AppDomain.CurrentDomain.UnhandledException += (_, args) => LogStartupError(args.ExceptionObject as Exception);
        }

        internal static bool AcquireInstance(Mutex mutex, bool handoff)
        {
            // Keep ownership through the Windows consent screen. Only the new
            // copy waits for the original to finish shutting down.
            try { return mutex.WaitOne(handoff ? 10000 : 0); }
            catch (AbandonedMutexException) { return true; }
        }

        protected override void OnStartup(StartupEventArgs e)
        {
            DispatcherUnhandledException += (_, args) =>
            {
                LogStartupError(args.Exception);
                MessageBox.Show("启动器遇到错误，请查看「程序文件」目录里的 launcher_startup.log。", "资源地图", MessageBoxButton.OK, MessageBoxImage.Error);
                args.Handled = true;
                Shutdown(1);
            };
            try
            {
                bool handoff = e.Args.Length == 1 && e.Args[0] == StartupPermissions.Handoff;
                try
                {
                    _instanceMutex = new Mutex(false, "PetitPlanetResourceMapLauncher_SingleInstance");
                    _ownsInstance = AcquireInstance(_instanceMutex, handoff);
                }
                catch (UnauthorizedAccessException)
                {
                    // A previously elevated launcher can own a mutex we cannot open.
                    _ownsInstance = false;
                }
                if (!_ownsInstance)
                {
                    MessageBox.Show("已有资源地图在运行，或无法取得启动锁。\n\n请查看已打开的窗口或系统托盘。如需切换版本，请先退出旧版。", "资源地图", MessageBoxButton.OK, MessageBoxImage.Information);
                    Shutdown();
                    return;
                }
                // Never inherit a different copy's PP_ROOT, theme or state.
                if (!LauncherEdition.HasServiceFiles)
                {
                    MessageBox.Show("缺少配套的「程序文件」或其中的服务文件。\n\n请先将整个 ZIP 解压到新文件夹，让「星布谷地资源地图.exe」和「程序文件」放在一起，再双击打开。",
                        "请完整解压地图", MessageBoxButton.OK, MessageBoxImage.Warning);
                    Shutdown();
                    return;
                }
                var permission = StartupPermissions.Prompt(handoff);
                if (permission == StartupPermissions.Result.Restarted ||
                    permission == StartupPermissions.Result.Exit)
                {
                    Shutdown();
                    return;
                }
                ThemeManager.Initialize();
                base.OnStartup(e);
                // Create no window, hotkeys, tray icon or state files on a
                // rejected startup. There is no implicit StartupUri fallback.
                var window = new ResourceMapLauncher.MainWindow();
                window.ShowStartupResult(permission);
                MainWindow = window;
                window.Show();
            }
            catch (Exception ex)
            {
                LogStartupError(ex);
                throw;
            }
        }

        private static readonly object StartupLogLock = new object();

        private static void LogStartupError(Exception? ex)
        {
            try
            {
                lock (StartupLogLock)
                {
                    var path = Path.Combine(LauncherEdition.Files, "launcher_startup.log");
                    if (File.Exists(path) && new FileInfo(path).Length > 1_000_000)
                    {
                        var lines = File.ReadAllLines(path);
                        File.WriteAllLines(path, lines.Skip(Math.Max(0, lines.Length - 500)));
                    }
                    File.AppendAllText(path,
                        $"[{DateTime.Now:yyyy-MM-dd HH:mm:ss}] {ex}{Environment.NewLine}");
                }
            }
            catch { }
        }

        protected override void OnExit(ExitEventArgs e)
        {
            try { if (_ownsInstance) _instanceMutex?.ReleaseMutex(); } catch { }
            _instanceMutex?.Dispose();
            base.OnExit(e);
        }
    }
}
