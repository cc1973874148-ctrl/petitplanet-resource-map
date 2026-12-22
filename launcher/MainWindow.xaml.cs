using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Net;
using System.Net.Http;
using System.Net.NetworkInformation;
using System.Runtime.InteropServices;
using System.Runtime.Serialization;
using System.Runtime.Serialization.Json;
using System.Text;
using System.Globalization;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Interop;
using System.Windows.Media;
using System.Windows.Threading;
using Drawing = System.Drawing;
using Forms = System.Windows.Forms;

namespace ResourceMapLauncher
{
    public partial class MainWindow : Window
    {
        private const string BaseUrl = LauncherEdition.BaseUrl;
        private const string TrayTitle = "星布谷地资源地图 · yueying维护版";

        [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
        private struct PROCESSENTRY32
        {
            public uint dwSize;
            public uint cntUsage;
            public uint th32ProcessID;
            public IntPtr th32DefaultHeapID;
            public uint th32ModuleID;
            public uint cntThreads;
            public uint th32ParentProcessID;
            public int pcPriClassBase;
            public uint dwFlags;
            [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 260)]
            public string szExeFile;
        }

        [DllImport("kernel32.dll", SetLastError = true)]
        private static extern IntPtr CreateToolhelp32Snapshot(uint dwFlags, uint th32ProcessID);
        [DllImport("kernel32.dll", CharSet = CharSet.Unicode)]
        private static extern bool Process32First(IntPtr hSnapshot, ref PROCESSENTRY32 lppe);
        [DllImport("kernel32.dll", CharSet = CharSet.Unicode)]
        private static extern bool Process32Next(IntPtr hSnapshot, ref PROCESSENTRY32 lppe);
        [DllImport("kernel32.dll")]
        private static extern bool CloseHandle(IntPtr hObject);
        [DllImport("user32.dll", CharSet = CharSet.Unicode)]
        private static extern IntPtr FindWindow(string? lpClassName, string lpWindowName);
        [DllImport("user32.dll", SetLastError = true)]
        private static extern bool RegisterHotKey(IntPtr hWnd, int id, uint fsModifiers, uint vk);
        [DllImport("user32.dll", SetLastError = true)]
        private static extern bool UnregisterHotKey(IntPtr hWnd, int id);

        private enum ServiceState { Stopped, Starting, Running, Stopping, Failed }

        private readonly string _root;
        private readonly HttpClient _http;
        private readonly DispatcherTimer _timer;
        private readonly object _logLock = new();
        private Process? _serverProcess;
        private ServiceState _serviceState = ServiceState.Stopped;
        private bool _busy;
        private bool _exiting;
        private bool _allowClose;
        private bool _syncingTheme;
        private bool? _lastGameFound;
        private const int WM_HOTKEY = 0x0312;
        private const int HOTKEY_CAPTURE_ID = 0x5101;
        private const int HOTKEY_AUTO_ID = 0x5102;
        private readonly HttpClient _hotkeyHttp;
        private HwndSource? _hotkeySource;
        private IntPtr _hotkeyHwnd;
        private HotkeySettings _hotkeySettings = new HotkeySettings();
        private long _lastFailureId;
        private bool _polling;
        private bool _hotkeyCapturePending;
        private bool _hotkeyAutoPending;
        private ToolboxWindow? _toolbox;
        private SettingsWindow? _settings;
        private Forms.NotifyIcon? _trayIcon;
        private TrayMenuWindow? _trayMenuWindow;
        private bool _closeChoiceOpen;
        private bool _profileReady;
        private bool _startupWarningOpen;
        private string _gameProfile = "auto";
        private bool _installWarningShown;
        // Check for an incomplete ZIP extraction before starting the bundled service.
        private static readonly string[] RequiredInstallFiles =
        {
            "snapshot_server.py", "snapshot_view.html", "snapshot_collect.py",
            "snapshot.py", "game_process.py", "capture_worker.py",
            "capture_diagnostics.py", "capture_feedback.py", "fish_shadow_info.py",
            "live_collector.py", "runtime_reader.py", "decode_metadata.py",
            "entity_extract.py", "codex_collector.py", "world_ops.py",
            "build_terrain_height.py", "field_audit.py", "game_profile.py",
            "runtime\\python.exe", "runtime\\python314.dll", "runtime\\DLLs\\_ctypes.pyd",
            "runtime\\Lib\\encodings\\__init__.py", "runtime\\Lib\\site-packages\\numpy\\__init__.py",
            "runtime\\Lib\\site-packages\\PIL\\__init__.py", "map-assets\\vendor\\three.min.js",
            "map-assets\\models-3d.json", "icons\\manifest.json", "state\\terrain_names.json",
            "state\\quality_by_config.json", "state\\quality_by_name.json",
            "state\\codex_catalog.json", "state\\recipe_catalog.json"
        };
        private static readonly string[] RequiredInstallDirs = { "runtime", "map-assets", "icons" };

        public MainWindow()
        {
            InitializeComponent();
            WindowFrame.AddRoundedFrame(this, Root, "E_D9C7A5");
            _root = LauncherEdition.Files;
            AppendLog("启动器启动 " + LauncherEdition.Id);
            _gameProfile = ReadGameProfile();
            ApplyGameProfileUI();
            _profileReady = true;
            _http = LauncherEdition.CreateClient(1.5);
            _hotkeyHttp = LauncherEdition.CreateClient(180);
            _timer = new DispatcherTimer { Interval = TimeSpan.FromSeconds(2) };
            _timer.Tick += Timer_Tick;
            ThemeManager.ThemeChanged += OnThemeChanged;
            SetState(ServiceState.Stopped);
        }

        internal void ShowStartupResult(StartupPermissions.Result permission)
        {
            bool admin = permission == StartupPermissions.Result.Elevated;
            PermissionLabel.Text = admin ? "管理员权限" : "普通权限";
            PermissionLabel.ToolTip = admin ? "已使用管理员权限运行。"
                : "如需重新选择权限，请先退出本启动器，再双击地图。";
            if (permission == StartupPermissions.Result.Cancelled)
                ServiceHint.Text = "已取消 Windows 授权，继续使用普通权限。";
            else if (permission == StartupPermissions.Result.Failed)
                ServiceHint.Text = "未取得管理员权限，已保留普通启动。";
        }

        private string GameProfilePath => Path.Combine(_root, "state", "game_profile.json");

        private string ReadGameProfile()
        {
            var value = "auto";
            try
            {
                var path = GameProfilePath;
                if (File.Exists(path))
                {
                    var text = File.ReadAllText(path, Encoding.UTF8);
                    foreach (var candidate in new[] { "auto", "domestic", "international" })
                    {
                        if (text.IndexOf("\"" + candidate + "\"", StringComparison.OrdinalIgnoreCase) >= 0)
                        {
                            value = candidate;
                            break;
                        }
                    }
                }
            }
            catch { }
            return value;
        }

        private bool WriteGameProfile(string value)
        {
            try
            {
                var dir = Path.Combine(_root, "state");
                Directory.CreateDirectory(dir);
                var tmp = GameProfilePath + ".tmp";
                File.WriteAllText(tmp,
                    "{\"profile\":\"" + value + "\"}\n",
                    new UTF8Encoding(false));
                if (File.Exists(GameProfilePath)) File.Replace(tmp, GameProfilePath, null);
                else File.Move(tmp, GameProfilePath);
                return true;
            }
            catch (Exception ex)
            {
                AppendLog("保存游戏区服设置失败：" + ex.Message);
                return false;
            }
        }

        private void ApplyGameProfileUI()
        {
            try
            {
                ProfileAuto.IsChecked = _gameProfile == "auto";
                ProfileDomestic.IsChecked = _gameProfile == "domestic";
                ProfileInternational.IsChecked = _gameProfile == "international";
            }
            catch { }
        }

        private void UpdateProfileControls()
        {
            try
            {
                var canChange = _serviceState == ServiceState.Stopped || _serviceState == ServiceState.Failed;
                ProfileAuto.IsEnabled = canChange;
                ProfileDomestic.IsEnabled = canChange;
                ProfileInternational.IsEnabled = canChange;
                var tip = canChange
                    ? "游戏区服：自动按配置/元数据判断；也可手动强制国服或国际服。切换后下一次抓取生效。"
                    : "本地服务已启动，区服已锁定。请先停止服务，再切换区服。";
                ProfileAuto.ToolTip = tip;
                ProfileDomestic.ToolTip = tip;
                ProfileInternational.ToolTip = tip;
            }
            catch { }
        }

        private void GameProfile_Checked(object sender, RoutedEventArgs e)
        {
            if (!_profileReady) return;
            if (_serviceState != ServiceState.Stopped && _serviceState != ServiceState.Failed)
            {
                ApplyGameProfileUI();
                return;
            }
            if (sender is not RadioButton radio || radio.Tag is not string value) return;
            if (value != "auto" && value != "domestic" && value != "international") return;
            if (_gameProfile == value) return;
            if (!WriteGameProfile(value))
            {
                ApplyGameProfileUI();
                ServiceHint.Text = "区服设置未保存。请将地图完整解压到可写目录后重试。";
                return;
            }
            _gameProfile = value;
            AppendLog("游戏区服设置：" + value + "（下一次抓取生效）");
        }

        private List<string> MissingInstallFiles()
        {
            var missing = new List<string>();
            foreach (var rel in RequiredInstallFiles)
            {
                if (!File.Exists(Path.Combine(_root, rel))) missing.Add(rel.Replace("\\\\", "\\"));
            }
            foreach (var dir in RequiredInstallDirs)
            {
                if (!Directory.Exists(Path.Combine(_root, dir))) missing.Add(dir + "\\");
            }
            return missing;
        }

        internal static bool CanWriteState(string path)
        {
            try
            {
                Directory.CreateDirectory(path);
                var probe = Path.Combine(path, ".write-" + Guid.NewGuid().ToString("N") + ".tmp");
                using var file = new FileStream(probe, FileMode.CreateNew, FileAccess.Write,
                    FileShare.None, 1, FileOptions.DeleteOnClose);
                file.WriteByte(1);
                file.Flush();
                return true;
            }
            catch (IOException) { return false; }
            catch (UnauthorizedAccessException) { return false; }
            catch (System.Security.SecurityException) { return false; }
        }

        private bool CheckInstallComplete()
        {
            var missing = MissingInstallFiles();
            if (missing.Count == 0)
            {
                if (CanWriteState(Path.Combine(_root, "state"))) return true;
                SetState(ServiceState.Failed);
                ServiceHint.Text = "程序文件里的 state 目录无法写入，请解压到新的可写文件夹。";
                return false;
            }

            AppendLog("启动前检查失败：安装文件不完整，缺少 " + string.Join("、", missing));
            SetState(ServiceState.Failed);
            ServiceHint.Text = "安装文件不完整，请将压缩包完整解压到新目录后再试。";
            if (!_installWarningShown)
            {
                _installWarningShown = true;
                var detail = string.Join("\n", missing.Take(12).Select(m => "  · " + m));
                if (missing.Count > 12) detail += "\n  · 等共 " + missing.Count + " 项";
                var nested = "";
                try
                {
                    var child = Directory.Exists(_root)
                        ? Directory.GetDirectories(_root).FirstOrDefault(d => File.Exists(Path.Combine(d, "snapshot_server.py")))
                        : null;
                    if (child != null)
                        nested = "\n\n检测到文件实际位于子目录：\n" + child +
                                 "\n请进入该子目录运行程序，或完整解压到新目录。";
                }
                catch { }
                MessageBox.Show(this,
                    "安装文件不完整，无法启动本地服务。\n\n缺少：\n" + detail + nested +
                    "\n\n请将维护版 ZIP 完整解压到新目录后再运行。\n" +
                    "请保留压缩包内的目录结构，不要只复制 EXE。\n" +
                    "请保留旧目录及其数据。\n\n" +
                    "当前目录：" + _root,
                    "安装文件不完整",
                    MessageBoxButton.OK, MessageBoxImage.Warning);
            }
            DisposeServerProcess();
            return false;
        }

        protected override void OnSourceInitialized(EventArgs e)
        {
            base.OnSourceInitialized(e);
            _hotkeyHwnd = new WindowInteropHelper(this).Handle;
            if (_hotkeyHwnd != IntPtr.Zero)
            {
                _hotkeySource = HwndSource.FromHwnd(_hotkeyHwnd);
                _hotkeySource?.AddHook(HotkeyWndProc);
            }
            LoadHotkeySettings();
            ApplyHotkeys(notify: false);
        }

        protected override void OnClosed(EventArgs e)
        {
            _exiting = true;
            _timer.Stop();
            DisposeServerProcess();
            ThemeManager.ThemeChanged -= OnThemeChanged;
            UnregisterHotkeys();
            _hotkeySource?.RemoveHook(HotkeyWndProc);
            try { _hotkeyHttp.Dispose(); } catch { }
            try { _http.Dispose(); } catch { }
            DisposeTrayIcon();
            base.OnClosed(e);
        }

        private IntPtr HotkeyWndProc(IntPtr hwnd, int msg, IntPtr wParam, IntPtr lParam, ref bool handled)
        {
            if (msg == WM_HOTKEY)
            {
                int id = wParam.ToInt32();
                if (id == HOTKEY_CAPTURE_ID)
                {
                    handled = true;
                    _ = HotkeyCaptureAsync();
                }
                else if (id == HOTKEY_AUTO_ID)
                {
                    handled = true;
                    _ = HotkeyToggleAutoAsync();
                }
            }
            return IntPtr.Zero;
        }

        private void LoadHotkeySettings()
        {
            try
            {
                var path = Path.Combine(_root, "state", "hotkeys.json");
                if (!File.Exists(path)) return;
                using var fs = File.OpenRead(path);
                var dto = (HotkeySettings?)new DataContractJsonSerializer(typeof(HotkeySettings)).ReadObject(fs);
                if (dto != null)
                {
                    _hotkeySettings = dto;
                    if (_hotkeySettings.capture == null) _hotkeySettings.capture = "";
                    if (_hotkeySettings.toggleAuto == null) _hotkeySettings.toggleAuto = "";
                }
            }
            catch (Exception ex)
            {
                AppendLog("hotkeys load failed: " + ex.Message);
            }
        }

        private bool SaveHotkeySettings()
        {
            var dir = Path.Combine(_root, "state");
            var path = Path.Combine(dir, "hotkeys.json");
            var tmp = Path.Combine(dir, ".keys-" + Guid.NewGuid().ToString("N") + ".tmp");
            try
            {
                Directory.CreateDirectory(dir);
                using (var fs = new FileStream(tmp, FileMode.CreateNew, FileAccess.Write, FileShare.None))
                    new DataContractJsonSerializer(typeof(HotkeySettings)).WriteObject(fs, _hotkeySettings);
                if (File.Exists(path)) File.Replace(tmp, path, null);
                else File.Move(tmp, path);
                return true;
            }
            catch (Exception ex)
            {
                AppendLog("hotkeys save failed: " + ex.Message);
                return false;
            }
            finally { try { File.Delete(tmp); } catch { } }
        }

        private void UnregisterHotkeys()
        {
            if (_hotkeyHwnd == IntPtr.Zero) return;
            try { UnregisterHotKey(_hotkeyHwnd, HOTKEY_CAPTURE_ID); } catch { }
            try { UnregisterHotKey(_hotkeyHwnd, HOTKEY_AUTO_ID); } catch { }
        }

        private bool ApplyHotkeys(bool notify)
        {
            UnregisterHotkeys();
            var failures = new List<string>();
            if (!string.IsNullOrWhiteSpace(_hotkeySettings.capture))
            {
                if (HotkeyUtil.TryParse(_hotkeySettings.capture, out var mods, out var vk, out _) &&
                    RegisterHotKey(_hotkeyHwnd, HOTKEY_CAPTURE_ID, mods | HotkeyUtil.MOD_NOREPEAT, vk))
                    AppendLog("hotkey capture=" + _hotkeySettings.capture);
                else
                {
                    failures.Add("抓取一次：" + _hotkeySettings.capture);
                    AppendLog("hotkey capture register failed: " + _hotkeySettings.capture);
                }
            }
            if (!string.IsNullOrWhiteSpace(_hotkeySettings.toggleAuto))
            {
                if (HotkeyUtil.TryParse(_hotkeySettings.toggleAuto, out var mods, out var vk, out _) &&
                    RegisterHotKey(_hotkeyHwnd, HOTKEY_AUTO_ID, mods | HotkeyUtil.MOD_NOREPEAT, vk))
                    AppendLog("hotkey toggleAuto=" + _hotkeySettings.toggleAuto);
                else
                {
                    failures.Add("开始/停止持续抓取：" + _hotkeySettings.toggleAuto);
                    AppendLog("hotkey auto register failed: " + _hotkeySettings.toggleAuto);
                }
            }
            ShortcutNotice.Visibility = failures.Count == 0 ? Visibility.Collapsed : Visibility.Visible;
            ShortcutNotice.ToolTip = string.Join(Environment.NewLine, failures);
            if (failures.Count > 0)
            {
                // During startup keep any shortcut that did register successfully.
                if (!notify)
                {
                    const string conflict = "部分快捷键不可用，请在设置中更换冲突的组合。";
                    // OnSourceInitialized runs after the permission decision.
                    ServiceHint.Text = IsLoaded ? conflict : ServiceHint.Text + " " + conflict;
                }
                if (notify)
                    MessageBox.Show(this,
                        "以下快捷键已被其他程序占用或不受支持，未生效：\n\n" + string.Join("\n", failures),
                        "快捷键注册失败", MessageBoxButton.OK, MessageBoxImage.Warning);
                return false;
            }
            return true;
        }

        private void OpenHotkeySettings()
        {
            var old = _hotkeySettings;
            var dlg = new HotkeyWindow(_hotkeySettings) { Owner = this };
            if (dlg.ShowDialog() != true) return;
            _hotkeySettings = dlg.Result;
            if (!ApplyHotkeys(notify: true))
            {
                _hotkeySettings = old;
                ApplyHotkeys(notify: false);
                return;
            }
            if (!SaveHotkeySettings())
            {
                _hotkeySettings = old;
                ApplyHotkeys(notify: false);
                MessageBox.Show(this, "快捷键未保存，已恢复原设置。请确认程序文件里的 state 目录可写。",
                    "保存快捷键失败", MessageBoxButton.OK, MessageBoxImage.Warning);
            }
        }

        private static T? ReadJson<T>(string json) where T : class
        {
            try
            {
                using var ms = new MemoryStream(Encoding.UTF8.GetBytes(json));
                return (T?)new DataContractJsonSerializer(typeof(T)).ReadObject(ms);
            }
            catch { return null; }
        }

        private void ShortcutFeedback(string message)
        {
            if (_exiting || _busy) return;
            ServiceHint.Text = message;
            AppendLog(message);
        }

        internal static string HotkeyCaptureMessage(int httpStatus, string? reason) => httpStatus switch
        {
            200 => "快捷键抓取完成，请在地图中查看结果。",
            409 when reason == "service_changed" => "服务已更换，本次快捷键抓取已取消。",
            409 when reason == "capture_in_progress" => "已有抓取任务正在进行，请等待本次任务结束。",
            503 => "地图服务正在停止，本次快捷键抓取已取消。",
            500 => "快捷键抓取失败，请查看错误摘要。",
            _ => "暂时无法确认快捷键抓取结果，请检查服务状态。"
        };

        private async Task HotkeyCaptureAsync()
        {
            if (_hotkeyCapturePending) return;
            _hotkeyCapturePending = true;
            try
            {
                var process = _serverProcess;
                var pid = await GetServicePidAsync();
                if (!pid.HasValue)
                {
                    ShortcutFeedback("快捷键未生效，请先启动服务并等待就绪。");
                    return;
                }
                using var req = LauncherEdition.Post("/api/snapshot/capture", pid.Value);
                req.Headers.Add("X-PetitPlanet-Trigger", "hotkey");
                using var resp = await _hotkeyHttp.SendAsync(req);
                // The endpoint completes the capture before replying. A conflict
                // can mean either a busy worker or a different server.
                var reason = resp.StatusCode == HttpStatusCode.Conflict
                    ? ReadJson<CaptureConflict>(await resp.Content.ReadAsStringAsync())?.error : null;
                if (!CanUseService(process) || process!.Id != pid.Value) return;
                ServiceHint.Text = HotkeyCaptureMessage((int)resp.StatusCode, reason);
                AppendLog("快捷键抓取请求 HTTP " + (int)resp.StatusCode);
            }
            catch (Exception ex)
            {
                ShortcutFeedback("暂时无法确认快捷键抓取结果，请查看地图。");
                AppendLog("无法确认快捷键请求结果：" + ex.Message);
            }
            finally { _hotkeyCapturePending = false; }
        }

        private async Task HotkeyToggleAutoAsync()
        {
            if (_hotkeyAutoPending) return;
            _hotkeyAutoPending = true;
            try
            {
                var process = _serverProcess;
                if (!CanUseService(process))
                {
                    ShortcutFeedback("快捷键未生效，请先启动服务并等待就绪。");
                    return;
                }
                using var response = await _http.GetAsync(BaseUrl + "/api/auto/status");
                var status = response.IsSuccessStatusCode
                    ? ReadJson<AutoStatusDto>(await response.Content.ReadAsStringAsync()) : null;
                if (!CanUseService(process)) return;
                var pid = await GetServicePidAsync();
                if (!pid.HasValue || !CanUseService(process) || status == null || !status.ok ||
                    status.server_pid != pid.Value || status.edition != LauncherEdition.Id)
                {
                    ShortcutFeedback("无法确认当前持续抓取状态，已取消切换。");
                    return;
                }
                bool on = !status.on;
                double interval = status.interval > 0 ? status.interval : 10.0;
                using var req = LauncherEdition.Post("/api/auto", pid.Value);
                req.Headers.Add("X-PetitPlanet-Trigger", "hotkey");
                req.Content = new StringContent(
                    "{\"on\":" + (on ? "true" : "false") + ",\"interval\":" +
                    interval.ToString("0.###", CultureInfo.InvariantCulture) + "}",
                    Encoding.UTF8, "application/json");
                using var resp = await _hotkeyHttp.SendAsync(req);
                if (!CanUseService(process)) return;
                if (!resp.IsSuccessStatusCode)
                    ShortcutFeedback("持续抓取未切换，请检查本地服务状态。");
                else
                    ServiceHint.Text = on ? "已请求开启持续抓取。" : "已请求停止持续抓取。";
                AppendLog((on ? "快捷键开启持续抓取" : "快捷键停止持续抓取") + " HTTP " + (int)resp.StatusCode);
            }
            catch (Exception ex)
            {
                ShortcutFeedback("暂时无法确认持续抓取设置，请查看地图。");
                AppendLog("无法确认持续抓取设置：" + ex.Message);
            }
            finally { _hotkeyAutoPending = false; }
        }

        private bool OwnsLiveProcess(Process? process)
        {
            if (process == null || !ReferenceEquals(process, _serverProcess)) return false;
            try { return !process.HasExited; }
            catch { return false; }
        }

        private bool CanUseService(Process? process) =>
            !_exiting && !_busy && _serviceState == ServiceState.Running && OwnsLiveProcess(process);

        private async Task<SnapshotStatusDto?> ReadOwnedStatusAsync(Process? process)
        {
            if (!OwnsLiveProcess(process)) return null;
            try
            {
                using var resp = await _http.GetAsync(BaseUrl + "/api/snapshot/status");
                if (!resp.IsSuccessStatusCode) return null;
                var json = await resp.Content.ReadAsStringAsync();
                var status = ReadJson<SnapshotStatusDto>(json);
                if (status == null || status.edition != LauncherEdition.Id ||
                    !OwnsLiveProcess(process) || status.server_pid != process!.Id) return null;
                status.RawJson = json;
                return status;
            }
            catch { return null; }
        }

        private async Task<int?> GetServicePidAsync()
        {
            var process = _serverProcess;
            if (!CanUseService(process) || await ReadOwnedStatusAsync(process) == null ||
                !CanUseService(process)) return null;
            return process!.Id;
        }

        private async Task OpenMapAsync()
        {
            if ((await GetServicePidAsync()).HasValue) OpenLocalMap();
            else if (_serviceState == ServiceState.Running)
            {
                PrimaryButton.IsEnabled = false;
                ServiceHint.Text = "未能确认本地服务，请稍后重试。";
            }
        }

        private void ShowCaptureStatus(SnapshotStatusDto status)
        {
            if (string.IsNullOrWhiteSpace(status.last_error_summary))
            {
                if (!status.capturing) ClearCaptureFeedback();
                return;
            }
            if (status.last_error_id <= 0 || status.last_error_id == _lastFailureId) return;
            _lastFailureId = status.last_error_id;
            CaptureFailureTitle.Text = status.last_error_trigger switch
            {
                "manual" => "单次抓取失败",
                "hotkey" => "快捷键抓取失败",
                "auto" => "持续抓取失败",
                "codex" => "图鉴抓取失败",
                _ => "最近一次抓取失败"
            };
            CaptureSummary.Text = status.last_error_summary!.Trim().Replace("\r\n", "\n").Replace("\n", Environment.NewLine);
            if (status.last_error_phase == "open_target" && status.last_error_category == "permission" &&
                status.last_error_code == 5)
                CaptureSummary.Text += Environment.NewLine + "地图运行权限 · " + PermissionLabel.Text;
            CaptureSummary.ScrollToHome();
            CopyFailureButton.Content = "复制错误摘要";
            UsageSteps.Visibility = Visibility.Collapsed;
            CaptureFeedback.Visibility = Visibility.Visible;
            if (_trayIcon != null) _trayIcon.Text = TrayTitle + " · " + CaptureFailureTitle.Text;
        }

        private void ClearCaptureFeedback()
        {
            if (_lastFailureId == 0) return;
            _lastFailureId = 0;
            CaptureSummary.Clear();
            CaptureFeedback.Visibility = Visibility.Collapsed;
            UsageSteps.Visibility = Visibility.Visible;
            if (_trayIcon != null) _trayIcon.Text = TrayTitle;
        }

        private void CopyFailure_Click(object sender, RoutedEventArgs e)
        {
            if (_lastFailureId == 0 || string.IsNullOrWhiteSpace(CaptureSummary.Text)) return;
            try
            {
                Clipboard.SetText(CaptureSummary.Text);
                CopyFailureButton.Content = "已复制";
            }
            catch (Exception)
            {
                CaptureSummary.Focus();
                CaptureSummary.SelectAll();
                CopyFailureButton.Content = "剪贴板忙，请按 Ctrl+C";
            }
        }

        private void Window_Loaded(object sender, RoutedEventArgs e)
        {
            UpdateGameStatus();
            EnsureTrayIcon();
            _timer.Start();
            UpdateThemeButton();
        }

        private void Window_SizeChanged(object sender, SizeChangedEventArgs e)
        {
            if (Root != null && Root.ActualWidth > 0 && Root.ActualHeight > 0)
                Root.Clip = new RectangleGeometry(new Rect(0, 0, Root.ActualWidth, Root.ActualHeight), 16, 16);
        }

        private void Window_Closing(object? sender, CancelEventArgs e)
        {
            if (_allowClose) return;
            e.Cancel = true;
            // Alt+F4 enters Closing before the choice dialog. Finish the
            // cancelled native close before a choice can call Close again.
            if (!_exiting && !_closeChoiceOpen)
                Dispatcher.BeginInvoke(new Action(() => _ = ShowCloseChoiceAsync()));
        }

        private void TitleBar_MouseLeftButtonDown(object sender, MouseButtonEventArgs e)
        {
            if (e.ButtonState != MouseButtonState.Pressed) return;
            if (FindParent<Button>(e.OriginalSource as DependencyObject) != null) return;
            try
            {
                if (e.ClickCount == 2) return;
                DragMove();
            }
            catch { }
        }

        private static T? FindParent<T>(DependencyObject? child) where T : DependencyObject
        {
            while (child != null)
            {
                if (child is T match) return match;
                child = VisualTreeHelper.GetParent(child);
            }
            return null;
        }

        private void Minimize_Click(object sender, RoutedEventArgs e) => WindowState = WindowState.Minimized;

        private void Close_Click(object sender, RoutedEventArgs e) => _ = ShowCloseChoiceAsync();

        private void ExitButton_Click(object sender, RoutedEventArgs e) => _ = RequestExitAsync();

        private void TrayButton_Click(object sender, RoutedEventArgs e) => MinimizeToTray();

        private async Task ShowCloseChoiceAsync()
        {
            if (_exiting || _closeChoiceOpen) return;
            _closeChoiceOpen = true;
            try
            {
                var serviceRunning = _serverProcess != null;
                var dialog = new CloseChoiceWindow(serviceRunning) { Owner = this };
                dialog.ShowDialog();
                if (dialog.Result == CloseChoiceResult.MinimizeToTray)
                    MinimizeToTray();
                else if (dialog.Result == CloseChoiceResult.Exit)
                    await ExitWithoutPromptAsync();
            }
            finally
            {
                _closeChoiceOpen = false;
            }
        }

        private void MinimizeToTray()
        {
            if (_exiting || _startupWarningOpen) return;
            EnsureTrayIcon();
            if (_trayIcon == null)
            {
                WindowState = WindowState.Minimized;
                return;
            }
            try { _trayMenuWindow?.Close(); } catch { }
            try
            {
                foreach (var window in Application.Current.Windows.Cast<Window>().Where(w => !ReferenceEquals(w, this)).ToList())
                {
                    try { window.Close(); } catch { }
                }
            }
            catch { }
            WindowState = WindowState.Normal;
            _trayIcon.Visible = true;
            ShowInTaskbar = false;
            Hide();
            AppendLog("已最小化到系统托盘");
        }

        private void RestoreFromTray()
        {
            if (_exiting || _startupWarningOpen || _closeChoiceOpen) return;
            try { _trayMenuWindow?.Close(); } catch { }
            ShowInTaskbar = true;
            Show();
            WindowState = WindowState.Normal;
            try { Activate(); } catch { }
        }

        private void ShowTrayMenu()
        {
            if (_exiting || _startupWarningOpen || _closeChoiceOpen) return;
            try { _trayMenuWindow?.Close(); } catch { }
            ForgetExitedService();
            var menuProcess = _serverProcess;
            var serviceRunning = CanUseService(menuProcess);
            var busy = _busy || _serviceState == ServiceState.Starting || _serviceState == ServiceState.Stopping;
            var status = _serviceState switch
            {
                ServiceState.Running when !PrimaryButton.IsEnabled => "服务状态确认中",
                ServiceState.Running => _lastFailureId > 0 ? "抓取失败 · 主界面可复制" : "服务运行中",
                ServiceState.Starting => "服务启动中…",
                ServiceState.Stopping => "服务停止中…",
                ServiceState.Failed => "服务启动失败",
                _ => "服务已停止"
            };
            var menu = new TrayMenuWindow(serviceRunning, busy, status,
                () => _ = OpenMapAsync(),
                () =>
                {
                    // Resolve the action the menu actually displayed. Never toggle
                    // another process if a delayed tray click arrives after a restart.
                    if (_exiting || _busy || !ReferenceEquals(menuProcess, _serverProcess)) return;
                    if (serviceRunning)
                    {
                        if (CanUseService(menuProcess)) _ = StopServiceAsync();
                        else ForgetExitedService();
                    }
                    else if (menuProcess == null) _ = StartServiceAsync();
                },
                RestoreFromTray,
                () => OpenToolbox(),
                () => _ = ExitWithoutPromptAsync());
            _trayMenuWindow = menu;
            menu.Closed += (_, __) => { if (ReferenceEquals(_trayMenuWindow, menu)) _trayMenuWindow = null; };

            try
            {
                var cursor = Forms.Cursor.Position;
                var screen = Forms.Screen.FromPoint(cursor);
                var scale = 1.0;
                try
                {
                    var dpi = VisualTreeHelper.GetDpi(this);
                    scale = Math.Max(0.1, dpi.DpiScaleX);
                }
                catch { }
                var area = screen.WorkingArea;
                var left = area.Left / scale;
                var top = area.Top / scale;
                var right = area.Right / scale;
                var bottom = area.Bottom / scale;
                var x = cursor.X / scale - 8;
                var y = cursor.Y / scale - 8;
                if (x + menu.Width > right) x = right - menu.Width;
                if (y + menu.Height > bottom) y = cursor.Y / scale - menu.Height + 8;
                x = Math.Max(left, x);
                y = Math.Max(top, y);
                menu.Left = x;
                menu.Top = y;
            }
            catch { }
            menu.Show();
            try { menu.Activate(); } catch { }
        }

        private void EnsureTrayIcon()
        {
            if (_trayIcon != null) return;
            try
            {
                Drawing.Icon icon;
                try
                {
                    var exe = Process.GetCurrentProcess().MainModule?.FileName;
                    icon = !string.IsNullOrEmpty(exe) && System.IO.File.Exists(exe)
                        ? Drawing.Icon.ExtractAssociatedIcon(exe) ?? Drawing.SystemIcons.Application
                        : Drawing.SystemIcons.Application;
                }
                catch
                {
                    icon = Drawing.SystemIcons.Application;
                }

                _trayIcon = new Forms.NotifyIcon
                {
                    Icon = icon,
                    Text = TrayTitle,
                    Visible = true
                };
                _trayIcon.DoubleClick += (_, __) => Dispatcher.InvokeAsync(RestoreFromTray);
                _trayIcon.MouseUp += (_, args) =>
                {
                    if (args.Button == Forms.MouseButtons.Right)
                        Dispatcher.InvokeAsync(ShowTrayMenu);
                };
            }
            catch (Exception ex)
            {
                AppendLog("创建系统托盘图标失败：" + ex.Message);
            }
        }

        private void DisposeTrayIcon()
        {
            try { _trayMenuWindow?.Close(); } catch { }
            try { if (_trayIcon != null) _trayIcon.Visible = false; } catch { }
            try { _trayIcon?.Dispose(); } catch { }
            _trayIcon = null;
            _trayMenuWindow = null;
        }

        private async void PrimaryButton_Click(object sender, RoutedEventArgs e)
        {
            if (_busy) return;
            if (_serviceState == ServiceState.Running)
            {
                await OpenMapAsync();
                return;
            }
            await StartServiceAsync();
        }

        private async void StopButton_Click(object sender, RoutedEventArgs e) => await StopServiceAsync();

        private void RetryGame_Click(object sender, RoutedEventArgs e) => UpdateGameStatus();

        private void ToolboxButton_Click(object sender, RoutedEventArgs e) => OpenToolbox();

        private void OpenToolbox()
        {
            if (_toolbox != null)
            {
                try { _toolbox.Activate(); } catch { }
                return;
            }
            var win = new ToolboxWindow(_root, OpenSettings, GetServicePidAsync);
            _toolbox = win;
            var wasMinimized = WindowState == WindowState.Minimized;
            win.Closed += (_, __) =>
            {
                _toolbox = null;
                // Closing the toolbox must not minimize the main launcher. Restore it
                // if the owned-window activation path changed its state.
                if (!wasMinimized && WindowState == WindowState.Minimized)
                {
                    WindowState = WindowState.Normal;
                    try { Activate(); } catch { }
                }
            };
            win.Show();
        }

        private void OpenSettings()
        {
            if (_settings != null)
            {
                try { _settings.Activate(); } catch { }
                return;
            }
            var win = new SettingsWindow(OpenHotkeySettings, OpenLogFile, () => _ = ExportDiagnosticsAsync());
            _settings = win;
            try
            {
                if (IsVisible) win.Owner = this;
                else if (_toolbox != null && _toolbox.IsVisible) win.Owner = _toolbox;
            }
            catch { }
            win.Closed += (_, __) => { _settings = null; };
            win.Show();
        }

        private async Task ExportDiagnosticsAsync()
        {
            try
            {
                var statusJson = (await ReadOwnedStatusAsync(_serverProcess))?.RawJson ?? "";
                var path = await Task.Run(() => DiagnosticsExport.Export(_root, statusJson));
                if (_exiting) return;
                AppendLog("已导出本地日志");
                Process.Start(new ProcessStartInfo(Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.Windows), "explorer.exe"), "/select,\"" + path + "\"")
                {
                    UseShellExecute = true
                });
            }
            catch (Exception ex)
            {
                AppendLog("导出完整日志失败：" + ex);
                if (_exiting) return;
                MessageBox.Show(this, "导出完整日志失败：\n" + ex.Message, "完整日志", MessageBoxButton.OK, MessageBoxImage.Warning);
            }
        }

        private void OpenLogFile()
        {
            var path = Path.Combine(_root, "state", "launcher.log");
            try
            {
                Directory.CreateDirectory(Path.GetDirectoryName(path)!);
                if (!File.Exists(path))
                    File.WriteAllText(path, $"[{DateTime.Now:yyyy-MM-dd HH:mm:ss}] 日志文件已创建。{Environment.NewLine}");
                Process.Start(new ProcessStartInfo
                {
                    FileName = Path.Combine(Environment.SystemDirectory, "notepad.exe"),
                    Arguments = "\"" + path + "\"",
                    UseShellExecute = false
                });
            }
            catch (Exception ex)
            {
                AppendLog("打开日志失败：" + ex.Message);
                MessageBox.Show(this, "无法打开日志：" + ex.Message + "\n\n日志位置：" + path,
                    "资源地图", MessageBoxButton.OK, MessageBoxImage.Information);
            }
        }

        private void OpenLocalMap()
        {
            try
            {
                Process.Start(new ProcessStartInfo(BaseUrl + "/") { UseShellExecute = true });
            }
            catch (Exception ex)
            {
                ShowError("无法打开本地地图：" + ex.Message);
            }
        }

        private void ShowError(string message) => MessageBox.Show(this, message, "资源地图", MessageBoxButton.OK, MessageBoxImage.Warning);

        private void UpdateGameStatus()
        {
            var found = false;
            try
            {
                var processes = Process.GetProcessesByName("PetitPlanet");
                found = processes.Length > 0;
                foreach (var p in processes) p.Dispose();
            }
            catch { }

            if (!found)
            {
                // Avoid spawning a blocking tasklist process every two seconds
                // when the game is closed. Both fallbacks are in-process.
                found = IsGameRunningByToolhelp() || IsGameWindowPresent();
            }

            if (_lastGameFound != found)
            {
                _lastGameFound = found;
                AppendLog(found ? "检测到游戏进程 PetitPlanet.exe" : "未检测到游戏进程 PetitPlanet.exe");
            }

            GameTitle.Text = found ? "已检测到游戏" : "未检测到游戏";
            GameSub.Text = found ? "PetitPlanet.exe · 进程运行中" : "请启动 PetitPlanet.exe 并进入岛屿";
            GameDot.Fill = Brush(found ? "#6E9B47" : "#C08A3E");
        }

        private static bool IsGameRunningByToolhelp()
        {
            IntPtr snap = IntPtr.Zero;
            try
            {
                snap = CreateToolhelp32Snapshot(0x00000002, 0);
                if (snap == IntPtr.Zero || snap == new IntPtr(-1)) return false;
                var entry = new PROCESSENTRY32 { dwSize = (uint)Marshal.SizeOf(typeof(PROCESSENTRY32)) };
                if (!Process32First(snap, ref entry)) return false;
                do
                {
                    if (string.Equals(entry.szExeFile, "PetitPlanet.exe", StringComparison.OrdinalIgnoreCase))
                        return true;
                } while (Process32Next(snap, ref entry));
            }
            catch { }
            finally
            {
                if (snap != IntPtr.Zero && snap != new IntPtr(-1)) CloseHandle(snap);
            }
            return false;
        }

        private static bool IsGameWindowPresent()
        {
            try
            {
                return FindWindow(null, "星布谷地") != IntPtr.Zero;
            }
            catch { return false; }
        }

        private void OnThemeChanged()
        {
            Dispatcher.BeginInvoke(new Action(() =>
            {
                UpdateThemeButton();
                // Codex/recipe windows rebuild their code-created cards when
                // the theme changes. Detail rows are tiny and recreated on open,
                // so close just that popup if it is currently visible.
                foreach (var w in Application.Current.Windows.Cast<Window>()
                    .Where(w => w is DetailWindow).ToList())
                {
                    try { w.Close(); } catch { }
                }
                var hint = ServiceHint.Text;
                var enabled = PrimaryButton.IsEnabled;
                SetState(_serviceState);
                ServiceHint.Text = hint;
                PrimaryButton.IsEnabled = enabled;
            }));
        }

        private void UpdateThemeButton()
        {
            if (ThemeSwitch == null) return;
            _syncingTheme = true;
            try
            {
                ThemeSwitch.IsChecked = ThemeManager.IsDark;
                ThemeSwitch.ToolTip = ThemeManager.IsDark ? "切换到浅色模式" : "切换到深色模式";
            }
            finally { _syncingTheme = false; }
        }

        private void ThemeSwitch_Changed(object sender, RoutedEventArgs e)
        {
            if (_syncingTheme) return;
            ThemeManager.SetTheme(ThemeSwitch.IsChecked == true);
        }

        private async void Timer_Tick(object? sender, EventArgs e)
        {
            if (_polling || _exiting) return;
            _polling = true;
            try
            {
                ThemeManager.SyncFromDisk();
                UpdateThemeButton();
                UpdateGameStatus();
                if (_busy || _serviceState != ServiceState.Running) return;
                var process = _serverProcess;
                var status = await ReadOwnedStatusAsync(process);
                if (_busy || _exiting || !ReferenceEquals(process, _serverProcess)) return;
                if (!OwnsLiveProcess(process))
                {
                    DisposeServerProcess();
                    SetState(ServiceState.Stopped);
                    ServiceHint.Text = "本地服务已结束，请重新启动服务。";
                    return;
                }
                // A busy server can miss a poll. Never kill it or adopt another
                // listener on the strength of a transient network result.
                if (status == null)
                {
                    PrimaryButton.IsEnabled = false;
                    ServiceHint.Text = "暂时无法确认服务状态，正在重试。";
                    return;
                }
                if (!PrimaryButton.IsEnabled) SetState(ServiceState.Running);
                ShowCaptureStatus(status);
            }
            catch (Exception ex) { AppendLog("刷新服务状态失败：" + ex.Message); }
            finally { _polling = false; }
        }

        private bool ConfirmStartupWarning()
        {
            if (_startupWarningOpen) return false;
            _startupWarningOpen = true;
            try
            {
                var win = new StartupWarningWindow();
                if (IsVisible) win.Owner = this;
                return win.ShowDialog() == true;
            }
            finally
            {
                _startupWarningOpen = false;
            }
        }

        private void ForgetExitedService()
        {
            if (!_busy && _serverProcess != null && !OwnsLiveProcess(_serverProcess))
            {
                DisposeServerProcess();
                SetState(ServiceState.Stopped);
            }
        }

        private async Task StartServiceAsync()
        {
            ForgetExitedService();
            if (_busy || _exiting || _startupWarningOpen || _serverProcess != null) return;
            if (!ConfirmStartupWarning() || _exiting) return;
            _busy = true;
            SetState(ServiceState.Starting);
            try
            {
                if (!CheckInstallComplete()) return;
                // Check for listener conflicts before spawning Python, without
                // making an HTTP request to another installation or app.
                var occupied = IPGlobalProperties.GetIPGlobalProperties().GetActiveTcpListeners()
                    .Any(ep => ep.Port == 8791 && (ep.Address.Equals(IPAddress.Any) ||
                        ep.Address.Equals(IPAddress.Loopback) || ep.Address.Equals(IPAddress.IPv6Any)));
                if (occupied)
                {
                    SetState(ServiceState.Failed);
                    ServiceHint.Text = "8791 端口已占用。请先退出旧版地图或关闭占用该端口的程序，再重试。";
                    AppendLog(ServiceHint.Text);
                    return;
                }
                var psi = new ProcessStartInfo
                {
                    FileName = Path.Combine(_root, "runtime", "python.exe"),
                    Arguments = "-E -s -X utf8 snapshot_server.py 8791",
                    WorkingDirectory = _root,
                    UseShellExecute = false,
                    CreateNoWindow = true,
                    RedirectStandardOutput = true,
                    RedirectStandardError = true,
                    StandardOutputEncoding = new UTF8Encoding(false),
                    StandardErrorEncoding = new UTF8Encoding(false)
                };
                psi.EnvironmentVariables["PP_ROOT"] = _root;
                // A portable copy should not inherit another installation's
                // forced profile, process ID or player identity.
                foreach (var name in new[] { "PP_GAME_PROFILE", "PP_PLAYER_UID", "PETITPLANET_PID" })
                    psi.EnvironmentVariables.Remove(name);

                var process = new Process { StartInfo = psi };
                _serverProcess = process;
                AppendLog("启动本地服务：snapshot_server.py 8791");
                process.OutputDataReceived += (_, args) => { if (args.Data != null) AppendLog("PY " + args.Data); };
                process.ErrorDataReceived += (_, args) => { if (args.Data != null) AppendLog("PY-ERR " + args.Data); };
                if (!process.Start()) throw new InvalidOperationException("无法启动本地服务进程");
                process.BeginOutputReadLine();
                process.BeginErrorReadLine();

                var elapsed = Stopwatch.StartNew();
                while (!_exiting && OwnsLiveProcess(process) && elapsed.Elapsed < TimeSpan.FromSeconds(20))
                {
                    await Task.Delay(200);
                    if (_exiting) return;
                    var status = await ReadOwnedStatusAsync(process);
                    if (_exiting) return;
                    if (status == null) continue;
                    AppendLog("本地服务已就绪");
                    SetState(ServiceState.Running);
                    ShowCaptureStatus(status);
                    return;
                }
                if (!_exiting) throw new InvalidOperationException("无法确认服务版本与本次启动的进程，请检查安装包或端口。");
            }
            catch (Exception ex)
            {
                AppendLog("启动失败：" + ex.Message);
                DisposeServerProcess();
                SetState(ServiceState.Failed);
                if (ex is UnauthorizedAccessException || ex is Win32Exception win && win.NativeErrorCode == 5)
                    ServiceHint.Text = "Windows 拒绝启动本地服务，请检查解压目录和运行组件。";
                else if (ex is FileNotFoundException || ex is DirectoryNotFoundException)
                    ServiceHint.Text = "缺少运行组件，请将压缩包完整解压到新的可写目录。";
            }
            finally { _busy = false; }
        }

        private async Task StopServiceAsync(bool force = false)
        {
            if (_busy && !force) return;
            while (_busy) await Task.Delay(100);
            var process = _serverProcess;
            if (process == null) return;
            _busy = true;
            var shutdownClock = Stopwatch.StartNew();
            SetState(ServiceState.Stopping);
            try
            {
                // A previous instance or a different service may now own this
                // port. Only our own live process may receive the shutdown POST.
                var status = await ReadOwnedStatusAsync(process);
                if (status != null && OwnsLiveProcess(process))
                {
                    using var req = LauncherEdition.Post("/api/shutdown", status.server_pid);
                    req.Headers.Add("X-PetitPlanet-Stop", "1");
                    // A capture may still be unwinding. Allow the service's
                    // 12 + 2 second shutdown path to clean the map first.
                    using var stopClient = LauncherEdition.CreateClient(20);
                    using var response = await stopClient.SendAsync(req);
                    if (!response.IsSuccessStatusCode)
                        AppendLog("停止服务请求 HTTP " + (int)response.StatusCode);
                }
            }
            catch (Exception ex) { AppendLog("停止服务请求未完成：" + ex.Message); }
            finally
            {
                // Another tab may already be stopping this same process.
                // HTTP 202 acknowledges the request before cleanup completes.
                while (OwnsLiveProcess(process) && shutdownClock.Elapsed < TimeSpan.FromSeconds(20))
                    await Task.Delay(150);
                if (ReferenceEquals(process, _serverProcess)) DisposeServerProcess();
                SetState(ServiceState.Stopped);
                _busy = false;
            }
        }

        private static void KillProcessTree(Process process)
        {
            if (process == null) return;
            try
            {
                if (!process.HasExited)
                {
                    using (var killer = Process.Start(new ProcessStartInfo(Path.Combine(Environment.SystemDirectory, "taskkill.exe"),
                               "/PID " + process.Id + " /T /F")
                           { UseShellExecute = false, CreateNoWindow = true }))
                    {
                        try { killer?.WaitForExit(1500); } catch { }
                    }
                }
            }
            catch { }
            try { if (!process.HasExited) process.Kill(); } catch { }
        }

        private void DisposeServerProcess()
        {
            try
            {
                if (_serverProcess != null)
                {
                    KillProcessTree(_serverProcess);
                    _serverProcess.Dispose();
                }
            }
            catch { }
            _serverProcess = null;
        }

        private async Task RequestExitAsync()
        {
            if (_exiting) return;
            var shouldStop = _serverProcess != null;
            if (shouldStop)
            {
                var result = MessageBox.Show(this,
                    "退出软件会停止本地地图服务，浏览器中的地图页面将失效。\n\n确定退出吗？",
                    "退出星布谷地资源地图", MessageBoxButton.YesNo, MessageBoxImage.Question);
                if (result != MessageBoxResult.Yes) return;
            }
            await ExitWithoutPromptAsync();
        }

        private async Task ExitWithoutPromptAsync()
        {
            if (_exiting) return;
            _exiting = true;
            try
            {
                _timer.Stop();
                if (_serverProcess != null) await StopServiceAsync(force: true);
                foreach (var window in Application.Current.Windows.Cast<Window>().Where(w => !ReferenceEquals(w, this)).ToList())
                {
                    try { window.Close(); } catch { }
                }
            }
            catch (Exception ex) { AppendLog("退出时清理窗口失败：" + ex.Message); }
            finally
            {
                _allowClose = true;
                Close();
            }
        }

        private void SetState(ServiceState state)
        {
            _serviceState = state;
            if (state == ServiceState.Stopped || state == ServiceState.Starting) ClearCaptureFeedback();
            switch (state)
            {
                case ServiceState.Stopped:
                    StatusText.Text = "已停止";
                    StatusDot.Fill = Brush("#A38F70");
                    StatusPill.Background = Brush("#F5EEDF");
                    StatusPill.BorderBrush = Brush("#E4D5BA");
                    StatusText.Foreground = Brush("#8C7A5D");
                    PrimaryLabel.Text = "启动服务";
                    PrimaryIconOpen.Visibility = Visibility.Collapsed;
                    PrimaryIconPlay.Visibility = Visibility.Visible;
                    PrimaryButton.IsEnabled = true;
                    StopButton.Visibility = Visibility.Collapsed;
                    ServiceHint.Text = "点击启动本地服务，然后打开地图。";
                    break;
                case ServiceState.Starting:
                    StatusText.Text = "正在启动…";
                    StatusDot.Fill = Brush("#D5A947");
                    StatusPill.Background = Brush("#FFF5DF");
                    StatusPill.BorderBrush = Brush("#EAD5A5");
                    StatusText.Foreground = Brush("#8B6A2C");
                    PrimaryLabel.Text = "正在启动…";
                    PrimaryIconOpen.Visibility = Visibility.Collapsed;
                    PrimaryIconPlay.Visibility = Visibility.Collapsed;
                    PrimaryButton.IsEnabled = false;
                    StopButton.Visibility = Visibility.Collapsed;
                    ServiceHint.Text = "正在启动本地服务，请稍候…";
                    break;
                case ServiceState.Running:
                    StatusText.Text = "服务运行中";
                    StatusDot.Fill = Brush("#6E9B47");
                    StatusPill.Background = Brush("#EDF4E2");
                    StatusPill.BorderBrush = Brush("#CBDCA9");
                    StatusText.Foreground = Brush("#4F7339");
                    PrimaryLabel.Text = "打开资源地图";
                    PrimaryIconOpen.Visibility = Visibility.Visible;
                    PrimaryIconPlay.Visibility = Visibility.Collapsed;
                    PrimaryButton.IsEnabled = true;
                    StopButton.Visibility = Visibility.Visible;
                    ServiceHint.Text = "打开地图后，关闭网页仍会保留本地服务。";
                    break;
                case ServiceState.Stopping:
                    StatusText.Text = "正在停止…";
                    StatusDot.Fill = Brush("#D5A947");
                    StatusPill.Background = Brush("#FFF5DF");
                    StatusPill.BorderBrush = Brush("#EAD5A5");
                    StatusText.Foreground = Brush("#8B6A2C");
                    PrimaryLabel.Text = "正在停止…";
                    PrimaryIconOpen.Visibility = Visibility.Collapsed;
                    PrimaryIconPlay.Visibility = Visibility.Collapsed;
                    PrimaryButton.IsEnabled = false;
                    StopButton.Visibility = Visibility.Collapsed;
                    ServiceHint.Text = "正在停止本地服务，请稍候…";
                    break;
                case ServiceState.Failed:
                    StatusText.Text = "启动失败";
                    StatusDot.Fill = Brush("#C15B45");
                    StatusPill.Background = Brush("#FFF0EA");
                    StatusPill.BorderBrush = Brush("#EFC5B7");
                    StatusText.Foreground = Brush("#A34B37");
                    PrimaryLabel.Text = "重新启动";
                    PrimaryIconOpen.Visibility = Visibility.Collapsed;
                    PrimaryIconPlay.Visibility = Visibility.Visible;
                    PrimaryButton.IsEnabled = true;
                    StopButton.Visibility = Visibility.Collapsed;
                    ServiceHint.Text = "服务启动失败。请检查 state\\launcher.log，或确认 8791 端口未被占用。";
                    break;
            }
            UpdateProfileControls();
        }

        private static SolidColorBrush Brush(string hex)
        {
            return ThemeManager.Brush(hex);
        }

        private void AppendLog(string line)
        {
            try
            {
                lock (_logLock)
                {
                    var dir = Path.Combine(_root, "state");
                    Directory.CreateDirectory(dir);
                    var path = Path.Combine(dir, "launcher.log");
                    // Keep the log small enough to read: only the latest part is kept.
                    if (File.Exists(path) && new FileInfo(path).Length > 2_000_000)
                    {
                        var lines = File.ReadAllLines(path);
                        File.WriteAllLines(path, lines.Skip(Math.Max(0, lines.Length - 3000)));
                    }
                    File.AppendAllText(path,
                        $"[{DateTime.Now:yyyy-MM-dd HH:mm:ss}] {line}{Environment.NewLine}");
                }
            }
            catch { }
        }
    }
}

namespace ResourceMapLauncher
{
    [DataContract]
    internal class CaptureConflict
    {
        [DataMember(Name = "error")] public string? error { get; set; }
    }

    [DataContract]
    public class AutoStatusDto
    {
        [DataMember(Name = "ok")] public bool ok { get; set; }
        [DataMember(Name = "server_pid")] public int server_pid { get; set; }
        [DataMember(Name = "edition")] public string? edition { get; set; }
        [DataMember(Name = "on")] public bool on { get; set; }
        [DataMember(Name = "interval")] public double interval { get; set; }
        [DataMember(Name = "capturing")] public bool capturing { get; set; }
    }
}

namespace ResourceMapLauncher
{
    [DataContract]
    public class SnapshotStatusDto
    {
        internal string? RawJson { get; set; }
        [DataMember(Name = "ok")] public bool ok { get; set; }
        [DataMember(Name = "edition")] public string? edition { get; set; }
        [DataMember(Name = "server_pid")] public int server_pid { get; set; }
        [DataMember(Name = "last_error_summary")] public string? last_error_summary { get; set; }
        [DataMember(Name = "last_error_id")] public long last_error_id { get; set; }
        [DataMember(Name = "last_error_phase")] public string? last_error_phase { get; set; }
        [DataMember(Name = "last_error_category")] public string? last_error_category { get; set; }
        [DataMember(Name = "last_error_code")] public long? last_error_code { get; set; }
        [DataMember(Name = "last_error_trigger")] public string? last_error_trigger { get; set; }
        [DataMember(Name = "capturing")] public bool capturing { get; set; }
    }
}
