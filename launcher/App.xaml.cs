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

        protected override void OnStartup(StartupEventArgs e)
        {
            DispatcherUnhandledException += (_, args) =>
            {
                LogStartupError(args.Exception);
                MessageBox.Show("启动器遇到错误，详细信息已写入 launcher_startup.log。", "资源地图", MessageBoxButton.OK, MessageBoxImage.Error);
                args.Handled = true;
                Shutdown(1);
            };
            try
            {
                try
                {
                    _instanceMutex = new Mutex(true, "PetitPlanetResourceMapLauncher_SingleInstance", out _ownsInstance);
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
                var root = AppDomain.CurrentDomain.BaseDirectory;
                if (File.Exists(Path.Combine(root, "snapshot_server.py")) &&
                    !File.Exists(Path.Combine(root, "capture_feedback.py")))
                {
                    MessageBox.Show("当前目录可能混有其他版本文件。请把 A770 维护版完整解压到新目录再启动，保留旧目录及其数据。",
                        "请检查安装目录", MessageBoxButton.OK, MessageBoxImage.Warning);
                    Shutdown();
                    return;
                }
                ThemeManager.Initialize();
                base.OnStartup(e);
                // Create no window, hotkeys, tray icon or state files on a
                // rejected startup. There is no implicit StartupUri fallback.
                MainWindow = new ResourceMapLauncher.MainWindow();
                MainWindow.Show();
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
                    var path = Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "launcher_startup.log");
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
