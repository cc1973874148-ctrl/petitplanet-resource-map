using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Net.Http;
using System.Runtime.Serialization.Json;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Media;
using System.Windows.Media.Imaging;
using System.Windows.Threading;

namespace ResourceMapLauncher
{
    public partial class CodexWindow : Window
    {
        private readonly string _root;
        private readonly HttpClient _http = LauncherEdition.CreateClient(180);
        private readonly Func<Task<int?>> _getServicePid;
        private List<CodexItem> _items = new List<CodexItem>();
        private bool _initializing;
        private bool _capturing;
        private readonly DispatcherTimer _starsTimer;
        private DateTime _starsStamp = DateTime.MinValue;

        public CodexWindow(string root, Func<Task<int?>> getServicePid)
        {
            InitializeComponent();
            WindowFrame.AddRoundedFrame(this, Root, "E_DCC9A7");
            _root = root;
            _getServicePid = getServicePid;
            _initializing = true;
            CategoryBox.SelectedValue = "all";
            QualityBox.SelectedValue = "all";
            StarBox.SelectedValue = "0";
            StateBox.SelectedValue = "all";
            _initializing = false;
            UpdateSearchPlaceholder();
            LoadCodex();
            ThemeManager.ThemeChanged += OnThemeChanged;
            _starsTimer = new DispatcherTimer { Interval = TimeSpan.FromSeconds(1) };
            _starsTimer.Tick += (_, __) => RefreshStarsIfChanged();
            _starsTimer.Start();
            Closed += (_, __) => { _starsTimer.Stop(); _http.Dispose(); ThemeManager.ThemeChanged -= OnThemeChanged; };
        }

        private void OnThemeChanged()
        {
            if (!Dispatcher.CheckAccess()) { Dispatcher.BeginInvoke(new Action(OnThemeChanged)); return; }
            if (!IsLoaded) return;
            LoadCodex();
        }

        protected override void OnActivated(EventArgs e)
        {
            base.OnActivated(e);
            RefreshStarsIfChanged();
        }

        private DateTime StarFileStamp()
        {
            try
            {
                var path = Path.Combine(_root, "state", "star_map.json");
                return File.Exists(path) ? File.GetLastWriteTimeUtc(path) : DateTime.MinValue;
            }
            catch { return DateTime.MinValue; }
        }

        private void RefreshStarsIfChanged()
        {
            var stamp = StarFileStamp();
            if (stamp == _starsStamp) return;
            _starsStamp = stamp;
            var stars = ReadStars();
            foreach (var item in _items)
                item.MaxStars = stars.TryGetValue(item.ConfigId, out var s) ? s : 0;
            BuildStats();
            ApplyFilters();
        }

        private void Window_SizeChanged(object sender, SizeChangedEventArgs e)
        {
            if (Root != null && Root.ActualWidth > 0 && Root.ActualHeight > 0)
                Root.Clip = new RectangleGeometry(new Rect(0, 0, Root.ActualWidth, Root.ActualHeight), 20, 20);
        }

        private void Window_KeyDown(object sender, KeyEventArgs e)
        {
            if (e.Key == Key.Escape) Close();
        }

        private void Header_MouseLeftButtonDown(object sender, MouseButtonEventArgs e)
        {
            if (e.LeftButton != MouseButtonState.Pressed) return;
            try { DragMove(); } catch { }
        }

        private void Close_Click(object sender, RoutedEventArgs e) => Close();

        private void CodexCard_Click(object sender, MouseButtonEventArgs e)
        {
            if ((sender as FrameworkElement)?.DataContext is not CodexCard card) return;
            var win = new DetailWindow(card.Name, "生物图鉴", card.Icon, new (string, string)[]
            {
                ("种类", card.CategoryLabel),
                ("品质", card.QualityLabel),
                ("星级", card.StarLabel),
                ("解锁状态", card.StateBadge),
                ("所在地区 / 星系", string.IsNullOrEmpty(card.Region) || card.Region == card.SpawnGalaxy ? card.SpawnGalaxy : (card.SpawnGalaxy + " · " + card.Region).Trim(' ', '·')),
                ("出没地", card.SpawnArea),
                ("活跃季节", card.SpawnSeason),
                ("出没时间", card.SpawnTime),
                ("活跃天气", card.SpawnWeather)
            }) { Owner = this };
            win.ShowDialog();
        }

        private async void CaptureCodex_Click(object sender, RoutedEventArgs e)
        {
            if (_capturing) return;
            _capturing = true;
            CaptureCodexButton.IsEnabled = false;
            CaptureCodexButton.Content = "抓取中…";
            DataNotice.Text = "正在抓取图鉴数据…";
            try
            {
                var pid = await _getServicePid();
                if (!IsLoaded) return;
                if (!pid.HasValue)
                {
                    DataNotice.Text = "请先在本启动器中启动本地服务，待服务就绪后再试。";
                    return;
                }
                using var req = LauncherEdition.Post("/api/codex/capture", pid.Value);
                using var resp = await _http.SendAsync(req);
                var text = await resp.Content.ReadAsStringAsync();
                var result = ReadJsonText<CodexCaptureResponse>(text);
                if (!resp.IsSuccessStatusCode || result == null || !result.ok)
                {
                    DataNotice.Text = result?.error == "capture_in_progress"
                        ? "地图正在抓取，请稍后再试。"
                        : !string.IsNullOrWhiteSpace(result?.error_summary)
                            ? result!.error_summary
                            : $"未能获取图鉴数据（HTTP {(int)resp.StatusCode}），请稍后重试。";
                    return;
                }
                LoadCodex();
                DataNotice.Text = $"已抓取图鉴数据：{result.configs} 条，{result.unlocked} 条已解锁";
            }
            catch (Exception ex)
            {
                DataNotice.Text = "未能确认图鉴抓取结果（" + ex.Message + "）";
            }
            finally
            {
                _capturing = false;
                CaptureCodexButton.IsEnabled = true;
                CaptureCodexButton.Content = "抓取图鉴";
            }
        }

        // A snapshot can replace the displayed account while the confirmation
        // dialog is open. Send the original file time, never the account ID.
        internal static string ViewVersion(DateTime stamp) =>
            stamp == DateTime.MinValue ? "missing" :
            (stamp - new DateTime(1970, 1, 1, 0, 0, 0, DateTimeKind.Utc)).Ticks.ToString(CultureInfo.InvariantCulture);

        private async void ClearCodexCache_Click(object sender, RoutedEventArgs e)
        {
            if (_capturing) return;
            string confirmedVersion = ViewVersion(_starsStamp);
            if (MessageBox.Show("清除当前显示账号的图鉴缓存和本地星级记录？其他账号的历史会保留。无法确认记录归属时将取消清理。",
                    "清除图鉴缓存", MessageBoxButton.YesNo, MessageBoxImage.Warning, MessageBoxResult.No) != MessageBoxResult.Yes)
                return;
            _capturing = true;
            ClearCodexCacheButton.IsEnabled = false;
            try
            {
                var pid = await _getServicePid();
                if (!IsLoaded) return;
                if (!pid.HasValue)
                {
                    DataNotice.Text = "请先在本启动器中启动本地服务，待服务就绪后再试。";
                    return;
                }
                using var req = LauncherEdition.Post("/api/codex/cache/clear", pid.Value);
                req.Headers.Add("X-PetitPlanet-Codex-Version", confirmedVersion);
                using var resp = await _http.SendAsync(req);
                var text = await resp.Content.ReadAsStringAsync();
                var result = ReadJsonText<CodexCaptureResponse>(text);
                if (!resp.IsSuccessStatusCode || result == null || !result.ok)
                {
                    DataNotice.Text = !string.IsNullOrWhiteSpace(result?.error_summary)
                        ? result!.error_summary
                        : "未能清除图鉴缓存，请检查本地服务状态后再试。";
                    return;
                }
                LoadCodex();
                DataNotice.Text = "图鉴缓存已清除。下次抓取图鉴将重新建立进度缓存。";
            }
            catch (Exception ex)
            {
                DataNotice.Text = "未能确认缓存清除结果（" + ex.Message + "）";
            }
            finally
            {
                _capturing = false;
                ClearCodexCacheButton.IsEnabled = true;
            }
        }

        private static T? ReadJsonText<T>(string json) where T : class
        {
            try
            {
                using var ms = new MemoryStream(Encoding.UTF8.GetBytes(json));
                return (T?)new DataContractJsonSerializer(typeof(T)).ReadObject(ms);
            }
            catch { return null; }
        }

        private static T? ReadJson<T>(string path) where T : class
        {
            try
            {
                using var fs = File.OpenRead(path);
                return (T?)new DataContractJsonSerializer(typeof(T)).ReadObject(fs);
            }
            catch { return null; }
        }

        private Dictionary<string, int> ReadStars()
        {
            var map = new Dictionary<string, int>(StringComparer.Ordinal);
            try
            {
                var path = Path.Combine(_root, "state", "star_map.json");
                if (!File.Exists(path)) return map;
                var text = File.ReadAllText(path, Encoding.UTF8);
                foreach (Match m in Regex.Matches(text, "\"(\\d+)\"\\s*:\\s*(\\d+)"))
                {
                    if (int.TryParse(m.Groups[2].Value, out var stars))
                        map[m.Groups[1].Value] = Math.Max(0, Math.Min(3, stars));
                }
            }
            catch { }
            return map;
        }

        private ImageSource? LoadIcon(string? file)
        {
            try
            {
                if (string.IsNullOrWhiteSpace(file)) return null;
                var path = Path.Combine(_root, "icons", file!);
                if (!File.Exists(path)) return null;
                var bmp = new BitmapImage();
                bmp.BeginInit();
                bmp.CacheOption = BitmapCacheOption.OnLoad;
                bmp.DecodePixelWidth = 72;
                bmp.UriSource = new Uri(path, UriKind.Absolute);
                bmp.EndInit();
                bmp.Freeze();
                return bmp;
            }
            catch { return null; }
        }

        private void LoadCodex()
        {
            var catalog = ReadJson<CodexCatalogFile>(Path.Combine(_root, "state", "codex_catalog.json"));
            _starsStamp = StarFileStamp();
            var stars = ReadStars();
            var result = new List<CodexItem>();
            foreach (var e in catalog?.entries ?? new List<CodexCatalogEntry>())
            {
                if (string.IsNullOrWhiteSpace(e.config_id) || string.IsNullOrWhiteSpace(e.name)) continue;
                var cfg = e.config_id!;
                result.Add(new CodexItem
                {
                    ConfigId = cfg,
                    Name = e.name!,
                    Category = e.category ?? "",
                    Quality = e.quality ?? "white",
                    LevelLabel = e.level_label ?? "",
                    Region = e.region ?? "",
                    Location = e.location ?? "",
                    SpawnArea = e.spawn_area ?? "",
                    SpawnGalaxy = e.spawn_galaxy ?? "",
                    SpawnTime = e.spawn_time ?? "",
                    SpawnWeather = e.spawn_weather ?? "",
                    SpawnSeason = e.spawn_season ?? "",
                    Icon = LoadIcon(e.icon),
                    MaxStars = stars.TryGetValue(cfg, out var s) ? s : 0
                });
            }
            _items = result;
            var hasStarData = stars.Count > 0;
            DataNotice.Text = hasStarData
                ? ""
                : "暂无图鉴进度，当前按未解锁显示。启动本地服务后可点击“抓取图鉴”。";
            BuildStats();
            ApplyFilters();
        }

        private Button MakeStatCard(string tag, string title, Color accent, string first, string second, string secondColor)
        {
            var btn = new Button
            {
                Tag = tag,
                Style = (Style)FindResource("StatStyle"),
                ToolTip = tag.StartsWith("quality:") ? "点击查看该品质未收集的生物" : "点击查看该星级未解锁的生物"
            };
            var panel = new StackPanel();
            var titleRow = new StackPanel { Orientation = Orientation.Horizontal };
            titleRow.Children.Add(new Border
            {
                Width = 8, Height = 8, CornerRadius = new CornerRadius(4),
                Background = new SolidColorBrush(accent), Margin = new Thickness(0, 0, 6, 0), VerticalAlignment = VerticalAlignment.Center
            });
            titleRow.Children.Add(new TextBlock
            {
                Text = title, FontSize = 11.5, FontWeight = FontWeights.Bold, Foreground = new SolidColorBrush(ThemeManager.Color(0x49, 0x35, 0x1F))
            });
            panel.Children.Add(titleRow);
            panel.Children.Add(new TextBlock
            {
                Text = first, FontSize = 10.5, Foreground = new SolidColorBrush(ThemeManager.Color(0x7E, 0x65, 0x42)), Margin = new Thickness(0, 4, 0, 0)
            });
            panel.Children.Add(new TextBlock
            {
                Text = second, FontSize = 10.5, FontWeight = FontWeights.Bold,
                Foreground = new SolidColorBrush(ThemeManager.ColorFromHex(secondColor)), Margin = new Thickness(0, 2, 0, 0)
            });
            btn.Content = panel;
            btn.Click += StatCard_Click;
            return btn;
        }

        private void BuildStats()
        {
            StatsPanel.Children.Clear();
            int total = _items.Count;
            int collected = _items.Count(i => i.MaxStars > 0);
            HeaderCount.Text = $"共 {total} 种 · 已收集 {collected} 种";

            var qualityDefs = new[]
            {
                (key: "white", title: "白色品质", color: ThemeManager.Color(0x92, 0x7E, 0x5A)),
                (key: "purple", title: "紫色品质", color: ThemeManager.Color(0x8A, 0x4F, 0xA0)),
                (key: "gold", title: "金色品质", color: ThemeManager.Color(0xB5, 0x83, 0x1D))
            };
            foreach (var q in qualityDefs)
            {
                var subset = _items.Where(i => i.Quality == q.key).ToList();
                int u = subset.Count(i => i.MaxStars > 0);
                StatsPanel.Children.Add(MakeStatCard("quality:" + q.key, q.title, q.color,
                    $"已解锁 {u} / {subset.Count}", $"还差 {subset.Count - u} 种未收集", "#B44A32"));
            }
            for (int star = 1; star <= 3; star++)
            {
                int u = _items.Count(i => i.MaxStars >= star);
                int missing = total - u;
                StatsPanel.Children.Add(MakeStatCard("star:" + star, star + " 星", ThemeManager.Color(0xC9, 0x9A, 0x3B),
                    $"已解锁 {u} / {total}", $"还差 {missing} 种未解锁", "#B44A32"));
            }
        }

        private void StatCard_Click(object sender, RoutedEventArgs e)
        {
            if (sender is not Button btn || btn.Tag is not string tag) return;
            _initializing = true;
            try
            {
                if (tag.StartsWith("quality:"))
                {
                    QualityBox.SelectedValue = tag.Substring("quality:".Length);
                }
                else if (tag.StartsWith("star:"))
                {
                    StarBox.SelectedValue = tag.Substring("star:".Length);
                }
                StateBox.SelectedValue = "missing";
            }
            finally { _initializing = false; }
            ApplyFilters();
        }

        private void Filter_Changed(object sender, EventArgs e)
        {
            UpdateSearchPlaceholder();
            if (_initializing) return;
            ApplyFilters();
        }

        private void UpdateSearchPlaceholder()
        {
            if (SearchPlaceholder != null)
                SearchPlaceholder.Visibility = string.IsNullOrEmpty(SearchBox?.Text) ? Visibility.Visible : Visibility.Collapsed;
        }

        private void ApplyFilters()
        {
            var query = (SearchBox.Text ?? "").Trim();
            var category = (CategoryBox.SelectedValue as string) ?? "all";
            var quality = (QualityBox.SelectedValue as string) ?? "all";
            var state = (StateBox.SelectedValue as string) ?? "all";
            var star = 0;
            int.TryParse(StarBox.SelectedValue as string, out star);

            var cards = new List<CodexCard>();
            foreach (var item in _items)
            {
                if (!string.IsNullOrEmpty(query) &&
                    item.Name.IndexOf(query, StringComparison.OrdinalIgnoreCase) < 0) continue;
                if (category != "all" && item.Category != category) continue;
                if (quality != "all" && item.Quality != quality) continue;
                bool unlocked = star == 0 ? item.MaxStars > 0 : item.MaxStars >= star;
                if (state == "unlocked" && !unlocked) continue;
                if (state == "missing" && unlocked) continue;

                var qColor = item.QualityColor;
                var qBrush = new SolidColorBrush(qColor);
                var qTint = new SolidColorBrush(item.QualityTint);
                bool ok = unlocked;
                string badge;
                Color badgeBg, badgeFg;
                if (ok)
                {
                    badge = star == 0 ? "已解锁" : $"{star}星已解锁";
                    badgeBg = ThemeManager.Color(0xE8, 0xF0, 0xDC);
                    badgeFg = ThemeManager.Color(0x54, 0x73, 0x3B);
                }
                else
                {
                    badge = star == 0 ? "未解锁" : $"缺{star}星";
                    badgeBg = ThemeManager.Color(0xFB, 0xEA, 0xE3);
                    badgeFg = ThemeManager.Color(0xA9, 0x53, 0x3B);
                }
                Color cardBg, border;
                if (item.Quality == "gold")
                {
                    cardBg = ThemeManager.Color(0xFB, 0xEC, 0xBE);
                    border = ThemeManager.Color(0xD2, 0xA8, 0x4C);
                }
                else if (item.Quality == "purple")
                {
                    cardBg = ThemeManager.Color(0xF0, 0xDF, 0xF7);
                    border = ThemeManager.Color(0xB7, 0x7A, 0xC8);
                }
                else
                {
                    cardBg = ThemeManager.Color(0xF3, 0xEB, 0xDD);
                    border = ThemeManager.Color(0xBF, 0xAE, 0x92);
                }
                if (!ok) border = ThemeManager.Color(0xD8, 0xA8, 0x98);

                cards.Add(new CodexCard
                {
                    Name = item.Name,
                    CategoryLabel = item.CategoryLabel,
                    QualityLabel = item.QualityLabel,
                    LevelLabel = item.LevelLabel,
                    Region = item.Region,
                    Location = item.Location,
                    SpawnArea = item.SpawnArea,
                    SpawnGalaxy = item.SpawnGalaxy,
                    SpawnTime = item.SpawnTime,
                    SpawnWeather = item.SpawnWeather,
                    SpawnSeason = item.SpawnSeason,
                    Icon = item.Icon,
                    IconOpacity = ok ? 1.0 : 0.72,
                    StarText = new string('★', item.MaxStars) + new string('☆', 3 - item.MaxStars),
                    StarLabel = item.MaxStars == 0 ? "未解锁" : $"最高 {item.MaxStars} 星",
                    StateBadge = badge,
                    QualityBrush = qBrush,
                    IconBackground = new SolidColorBrush(ThemeManager.Color(0xFF, 0xFD, 0xF7)),
                    BadgeBackground = new SolidColorBrush(badgeBg),
                    BadgeForeground = new SolidColorBrush(badgeFg),
                    CardBackground = new SolidColorBrush(cardBg),
                    CardBorder = new SolidColorBrush(border)
                });
            }
            CardsControl.ItemsSource = cards;
            EmptyHint.Visibility = cards.Count == 0 ? Visibility.Visible : Visibility.Collapsed;
            ResultCount.Text = $"显示 {cards.Count} / {_items.Count}";
            FilterSummary.Text = $"已解锁 {_items.Count(i => i.MaxStars > 0)} / {_items.Count}";
        }
    }
}
