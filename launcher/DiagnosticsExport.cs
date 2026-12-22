using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Runtime.InteropServices;
using System.Security.Principal;
using System.Text;

namespace ResourceMapLauncher
{
    /// <summary>
    /// One-click diagnostic export for support. It is deliberately read-only:
    /// it reads launcher/server state and logs, then writes one TXT file.
    /// </summary>
    public static class DiagnosticsExport
    {
        [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Auto)]
        private struct MEMORYSTATUSEX
        {
            public uint dwLength;
            public uint dwMemoryLoad;
            public ulong ullTotalPhys;
            public ulong ullAvailPhys;
            public ulong ullTotalPageFile;
            public ulong ullAvailPageFile;
            public ulong ullTotalVirtual;
            public ulong ullAvailVirtual;
            public ulong ullAvailExtendedVirtual;
        }

        [DllImport("kernel32.dll", CharSet = CharSet.Auto, SetLastError = true)]
        [return: MarshalAs(UnmanagedType.Bool)]
        private static extern bool GlobalMemoryStatusEx(ref MEMORYSTATUSEX lpBuffer);

        private static Dictionary<string, object>? Obj(object? o) => o as Dictionary<string, object>;

        private static object[] Arr(object? o) => o as object[] ?? Array.Empty<object>();

        private static string Str(Dictionary<string, object>? d, string key)
        {
            if (d == null || !d.TryGetValue(key, out var v) || v == null) return "";
            return v.ToString() ?? "";
        }

        private static long Long(Dictionary<string, object>? d, string key)
        {
            if (d == null || !d.TryGetValue(key, out var v) || v == null) return 0;
            try { return Convert.ToInt64(v); } catch { return 0; }
        }

        private static string FormatBytes(long bytes)
        {
            if (bytes < 0) return "0 B";
            double b = bytes;
            string[] units = { "B", "KB", "MB", "GB", "TB" };
            int i = 0;
            while (b >= 1024 && i < units.Length - 1) { b /= 1024; i++; }
            return $"{b:0.##} {units[i]}";
        }

        private static string FormatEpoch(object? value)
        {
            if (value == null) return "无";
            double sec;
            try { sec = Convert.ToDouble(value); } catch { return value.ToString() ?? "无"; }
            if (sec <= 0) return "无";
            try { return DateTimeOffset.FromUnixTimeSeconds((long)sec).ToLocalTime().ToString("yyyy-MM-dd HH:mm:ss"); }
            catch { return value.ToString() ?? "无"; }
        }

        private static void AppendTextFile(StringBuilder sb, string path, string title, int maxBytes)
        {
            sb.AppendLine($"===== {title} =====");
            if (!File.Exists(path)) { sb.AppendLine("（文件不存在）"); sb.AppendLine(); return; }
            try
            {
                var info = new FileInfo(path);
                sb.AppendLine($"文件: {path}");
                sb.AppendLine($"大小: {FormatBytes(info.Length)}，修改: {info.LastWriteTime:yyyy-MM-dd HH:mm:ss}");
                if (info.Length > maxBytes)
                {
                    sb.AppendLine($"（文件过大，仅保留最后 {FormatBytes(maxBytes)}；完整文件仍在原路径）");
                    using var fs = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.ReadWrite);
                    fs.Seek(-maxBytes, SeekOrigin.End);
                    using var sr = new StreamReader(fs, Encoding.UTF8, true);
                    sb.AppendLine(sr.ReadToEnd());
                }
                else
                {
                    using var fs = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.ReadWrite);
                    using var sr = new StreamReader(fs, Encoding.UTF8, true);
                    sb.AppendLine(sr.ReadToEnd());
                }
            }
            catch (Exception ex) { sb.AppendLine("（读取失败: " + ex.Message + "）"); }
            sb.AppendLine();
        }

        public static string Export(string root, string statusJson)
        {
            var sb = new StringBuilder();
            var terrain = new Dictionary<string, object>();
            var live = new Dictionary<string, object>();
            Dictionary<string, object>? status = null;
            try { status = MiniJson.Parse(statusJson ?? "") as Dictionary<string, object>; } catch { }

            string terrainPath = Path.Combine(root, "state", "terrain.json");
            string livePath = Path.Combine(root, "state", "live-latest.json");
            string timelinePath = Path.Combine(root, "state", "live-timeline.jsonl");
            string launcherLog = Path.Combine(root, "state", "launcher.log");
            try { if (File.Exists(terrainPath)) terrain = MiniJson.Parse(File.ReadAllText(terrainPath)) as Dictionary<string, object> ?? terrain; } catch { }
            try { if (File.Exists(livePath)) live = MiniJson.Parse(File.ReadAllText(livePath)) as Dictionary<string, object> ?? live; } catch { }

            void W(string line = "") => sb.AppendLine(line);

            W("============================================================");
            W(" 星布谷地资源地图 · yueying维护版 · 本地运行日志");
            W(" PetitPlanet Resource Map - Diagnostic Report");
            W("============================================================");
            W($"生成时间: {DateTime.Now:yyyy-MM-dd HH:mm:ss zzz}");
            W("说明: 本报告包含系统环境、运行状态、地图/实体统计、抓取历史和原始日志。");
            W("      日志可能包含路径、玩家昵称和 UID，请勿公开分享。反馈抓取失败时优先复制错误摘要。");
            W();

            // ---------- environment ----------
            W("===== 一、系统环境 =====");
            try
            {
                W($"操作系统: {Environment.OSVersion.VersionString}（{(Environment.Is64BitOperatingSystem ? "64 位" : "32 位")}）");
                W($"CPU 逻辑核心: {Environment.ProcessorCount}");
                W($"CLR: {Environment.Version}");
                try
                {
                    using var id = WindowsIdentity.GetCurrent();
                    var principal = new WindowsPrincipal(id);
                    W($"管理员运行: {(principal.IsInRole(WindowsBuiltInRole.Administrator) ? "是" : "否")}");
                }
                catch { W("管理员运行: 未知"); }
                var mem = new MEMORYSTATUSEX { dwLength = (uint)Marshal.SizeOf(typeof(MEMORYSTATUSEX)) };
                if (GlobalMemoryStatusEx(ref mem))
                {
                    ulong used = mem.ullTotalPhys >= mem.ullAvailPhys ? mem.ullTotalPhys - mem.ullAvailPhys : 0;
                    W($"物理内存: 总计 {FormatBytes((long)mem.ullTotalPhys)}，已用 {FormatBytes((long)used)}，可用 {FormatBytes((long)mem.ullAvailPhys)}，使用率 {mem.dwMemoryLoad}%");
                    W($"页面文件: 总计 {FormatBytes((long)mem.ullTotalPageFile)}，可用 {FormatBytes((long)mem.ullAvailPageFile)}");
                    ulong commitUsed = mem.ullTotalPageFile >= mem.ullAvailPageFile ? mem.ullTotalPageFile - mem.ullAvailPageFile : 0;
                    W($"提交限制(Commit Limit，物理内存+页面文件): 总计 {FormatBytes((long)mem.ullTotalPageFile)}，已用 {FormatBytes((long)commitUsed)}，可用 {FormatBytes((long)mem.ullAvailPageFile)}");
                }
                using var self = Process.GetCurrentProcess();
                W($"启动器进程: PID {self.Id}，工作集 {FormatBytes(self.WorkingSet64)}，私有内存 {FormatBytes(self.PrivateMemorySize64)}，线程 {self.Threads.Count}");
                var games = Process.GetProcessesByName("PetitPlanet");
                W($"PetitPlanet.exe 进程总数: {games.Length}");
                if (games.Length == 0) W("游戏进程: 未检测到 PetitPlanet.exe");
                foreach (var g in games)
                {
                    try
                    {
                        string start = "";
                        try { start = g.StartTime.ToString("yyyy-MM-dd HH:mm:ss"); } catch { }
                        int threads = -1;
                        try { threads = g.Threads.Count; } catch { }
                        string title = "";
                        try { title = g.MainWindowTitle ?? ""; } catch { }
                        W($"游戏进程: PID {g.Id}，线程数 {threads}，工作集 {FormatBytes(g.WorkingSet64)}，私有内存 {FormatBytes(g.PrivateMemorySize64)}，主窗口 {(string.IsNullOrEmpty(title) ? "无" : "有")}，启动 {start}");
                    }
                    catch (Exception ex) { W($"游戏进程: PID {g.Id}（读取失败: {ex.Message}）"); }
                    finally { g.Dispose(); }
                }
                try
                {
                    var drive = new DriveInfo(Path.GetPathRoot(root) ?? "C:\\");
                    W($"程序所在磁盘: {drive.Name}，总计 {FormatBytes(drive.TotalSize)}，可用 {FormatBytes(drive.AvailableFreeSpace)}");
                }
                catch { }
                W($"启动器版本: {System.Reflection.Assembly.GetExecutingAssembly().GetName().Version}");
            }
            catch (Exception ex) { W("系统环境读取失败: " + ex.Message); }
            W();

            // ---------- runtime status ----------
            W("===== 二、软件运行状态 / 抓取统计 =====");
            if (status == null) W("服务状态接口: 不可用（服务未运行或未启动）");
            else
            {
                W($"监控线程: {(status.TryGetValue("monitoring", out var mv) && Convert.ToBoolean(mv) ? "运行中" : "未运行")}");
                W($"正在抓取: {(status.TryGetValue("capturing", out var cv) && Convert.ToBoolean(cv) ? "是" : "否")}");
                W($"最近成功抓取: {FormatEpoch(status.TryGetValue("last_capture", out var lv) ? lv : null)}");
                W($"最近抓取错误: {Str(status, "last_error_summary")}");
                W($"持续抓取: {(status.TryGetValue("auto_on", out var av) && Convert.ToBoolean(av) ? "开启" : "关闭")}，间隔 {Str(status, "auto_interval")} 秒");
                W($"抓取请求总次数: {Long(status, "capture_requests")}（手动/快捷键页面请求）");
                var by = Obj(status.TryGetValue("capture_requests_by_trigger", out var bv) ? bv : null);
                if (by != null)
                {
                    W("  按触发来源: " + string.Join("，", by.Select(kv => $"{kv.Key}={kv.Value}")));
                }
                W($"自动抓取执行次数: {Long(status, "auto_captures")}");
            }
            W($"最近一次 App 日志中的抓取记录（仅用于交叉核对，见原始日志）: 请查看第六部分 launcher.log / live-timeline.jsonl");
            W();

            // ---------- map ----------
            W("===== 三、地图数据概要 =====");
            if (terrain.Count == 0) W("terrain.json: 不存在或无法解析（尚未生成地图或已停止服务）");
            else
            {
                W("terrain.json 顶层字段:");
                foreach (var kv in terrain)
                {
                    string kind = kv.Value is Dictionary<string, object> d ? $"字典({d.Count})" :
                                  kv.Value is object[] a ? $"数组({a.Length})" :
                                  kv.Value == null ? "null" : $"{kv.Value}";
                    W($"  {kv.Key}: {kind}");
                }
                W($"名称表: names={Obj(terrain.TryGetValue("names", out var n1) ? n1 : null)?.Count ?? 0}，" +
                  $"names_by_config={Obj(terrain.TryGetValue("names_by_config", out var n2) ? n2 : null)?.Count ?? 0}，" +
                  $"official_names_by_config={Obj(terrain.TryGetValue("official_names_by_config", out var n3) ? n3 : null)?.Count ?? 0}");
            }
            W();

            // ---------- entities ----------
            W("===== 四、实体数据概要 =====");
            if (live.Count == 0) W("live-latest.json: 不存在（尚未抓取地图，或已停止服务清空）");
            else
            {
                W($"captured_at: {Str(live, "captured_at")}");
                W($"frame: {Long(live, "frame")}，pid: {Long(live, "pid")}");
                var summ = Obj(live.TryGetValue("summary", out var sv) ? sv : null);
                W("summary: " + (summ == null ? "无" : string.Join("，", summ.Select(kv => kv.Key + "=" + (kv.Value?.ToString() ?? "")))));
                var players = Obj(live.TryGetValue("players", out var plv) ? plv : null);
                W($"附近玩家记录数: {players?.Count ?? 0}");
                var ents = Arr(live.TryGetValue("entities", out var ev) ? ev : null);
                W($"实体总数: {ents.Length}");
                var cats = new Dictionary<string, int>();
                var cfgs = new Dictionary<string, int>();
                foreach (var eo in ents)
                {
                    var e = Obj(eo);
                    if (e == null) continue;
                    string cat = string.IsNullOrEmpty(Str(e, "category")) ? "unknown" : Str(e, "category");
                    cats[cat] = cats.TryGetValue(cat, out var c) ? c + 1 : 1;
                    string cfg = Str(e, "config_id");
                    if (!string.IsNullOrEmpty(cfg)) cfgs[cfg] = cfgs.TryGetValue(cfg, out var cc) ? cc + 1 : 1;
                }
                W("按分类:");
                foreach (var kv in cats.OrderByDescending(x => x.Value)) W($"  {kv.Key}: {kv.Value}");
                var namemap = Obj(terrain.TryGetValue("names_by_config", out var nmv) ? nmv : null) ?? Obj(terrain.TryGetValue("names", out var nm2) ? nm2 : null);
                W("按 config_id Top 80（名称来自 terrain.json）:");
                foreach (var kv in cfgs.OrderByDescending(x => x.Value).Take(80))
                {
                    string name = "";
                    if (namemap != null && namemap.TryGetValue(kv.Key, out var nv) && nv != null) name = nv.ToString() ?? "";
                    W($"  {kv.Key}  x{kv.Value}  {name}");
                }
            }
            W();

            // ---------- raw JSON/logs ----------
            W("===== 五、构造数据 / 抓取分析 =====");
            AppendTextFile(sb, Path.Combine(root, "state", "capture-resources.jsonl"), "capture-resources.jsonl（每次抓取前后的系统/游戏内存、错误码、worker 阶段与输出）", 4 * 1024 * 1024);
            AppendTextFile(sb, Path.Combine(root, "state", "capture-failures.jsonl"), "capture-failures.jsonl（抓取失败时的详细上下文）", 4 * 1024 * 1024);
            AppendTextFile(sb, Path.Combine(root, "state", "capture-analysis.json"), "capture-analysis.json", 2 * 1024 * 1024);
            AppendTextFile(sb, Path.Combine(root, "state", "schema-audit.json"), "schema-audit.json", 2 * 1024 * 1024);
            AppendTextFile(sb, terrainPath, "terrain.json（原始，可能包含名称表）", 2 * 1024 * 1024);
            if (live.Count > 0)
            {
                var liveInfo = new FileInfo(livePath);
                if (liveInfo.Exists && liveInfo.Length <= 6 * 1024 * 1024)
                    AppendTextFile(sb, livePath, "live-latest.json（完整抓取快照）", 6 * 1024 * 1024);
                else
                {
                    sb.AppendLine("===== live-latest.json（完整抓取快照） =====");
                    sb.AppendLine($"文件过大或不可用（{(liveInfo.Exists ? FormatBytes(liveInfo.Length) : "不存在")}），未完整内嵌；原始文件仍在 state 目录。");
                    sb.AppendLine();
                }
            }

            W("===== 六、原始运行日志 =====");
            AppendTextFile(sb, launcherLog, "state/launcher.log", 2 * 1024 * 1024);
            AppendTextFile(sb, timelinePath, "state/live-timeline.jsonl（地图事件时间线，最后 3MB）", 3 * 1024 * 1024);
            var startup = Path.Combine(root, "launcher_startup.log");
            if (File.Exists(startup)) AppendTextFile(sb, startup, "launcher_startup.log", 1024 * 1024);

            W("===== 七、state 文件清单 =====");
            var stateDir = Path.Combine(root, "state");
            if (Directory.Exists(stateDir))
            {
                foreach (var f in new DirectoryInfo(stateDir).GetFiles().OrderBy(f => f.Name))
                    W($"  {f.Name,-32} {FormatBytes(f.Length),10}  {f.LastWriteTime:yyyy-MM-dd HH:mm:ss}");
            }
            else W("  state 目录不存在");
            W();

            W("===== 八、标签说明 =====");
            W("抓取请求总次数: UI 页面/快捷键发起的 /api/snapshot/capture 请求数（服务本次启动以来的计数）。");
            W("自动抓取执行次数: 自动持续抓取线程调用抓取的次数（本次启动以来）。");
            W("完整原始数据/日志已在本报告对应章节内嵌；超过上限的只保留末尾，并标注原因。");
            W("本工具只读取，不会修改游戏、地图数据或抓取状态。");
            W("============================================================");
            W("报告结束");

            // LocalAppData is writable even when Controlled Folder Access
            // protects Desktop/Documents. The caller opens this folder.
            string outDir = Path.Combine(
                Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                "PetitPlanetResourceMap", "yueying", "logs");
            Directory.CreateDirectory(outDir);
            string outPath = Path.Combine(outDir, $"PetitPlanet-yueying维护版-本地日志-{DateTime.Now:yyyyMMdd-HHmmss-fff}.txt");
            File.WriteAllText(outPath, sb.ToString(), new UTF8Encoding(true));
            return outPath;
        }
    }
}
