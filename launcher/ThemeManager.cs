using System;
using System.Collections.Generic;
using System.IO;
using System.Text.RegularExpressions;
using System.Windows;
using System.Windows.Media;

namespace ResourceMapLauncher
{
    /// <summary>
    /// Shared light/dark theme for the launcher and all of its windows. The map
    /// page reads the same state/theme.json, so changing the theme in either
    /// place changes the other and survives a restart.
    /// </summary>
    public static partial class ThemeManager
    {
        private static readonly object Gate = new object();
        private static ResourceDictionary? _themeDictionary;

        public static bool IsDark { get; private set; }
        public static event Action? ThemeChanged;

        public static string ThemeFilePath => Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "state", "theme.json");

        public static void Initialize()
        {
            lock (Gate)
            {
                var saved = ReadThemeFile();
                IsDark = saved == "dark";
                var dict = BuildDictionary();
                var resources = Application.Current?.Resources;
                if (resources != null)
                {
                    var merged = resources.MergedDictionaries;
                    if (_themeDictionary != null && merged.Contains(_themeDictionary))
                        merged.Remove(_themeDictionary);
                    merged.Insert(0, dict);
                }
                _themeDictionary = dict;
            }
        }

        public static void Toggle() => SetTheme(!IsDark);

        public static void SetTheme(bool dark, bool persist = true)
        {
            lock (Gate)
            {
                if (IsDark == dark && _themeDictionary != null)
                {
                    if (persist) PersistTheme(dark ? "dark" : "light");
                    return;
                }
                IsDark = dark;
                var dict = BuildDictionary();
                var resources = Application.Current?.Resources;
                if (resources != null)
                {
                    var merged = resources.MergedDictionaries;
                    if (_themeDictionary != null && merged.Contains(_themeDictionary))
                    {
                        var index = merged.IndexOf(_themeDictionary);
                        merged[index] = dict;
                    }
                    else
                    {
                        merged.Insert(0, dict);
                    }
                }
                _themeDictionary = dict;
                if (persist) PersistTheme(dark ? "dark" : "light");
            }
            ThemeChanged?.Invoke();
        }

        /// <summary>Read a choice made by the web page or another process.</summary>
        public static void SyncFromDisk()
        {
            string? saved;
            lock (Gate)
            {
                saved = ReadThemeFile();
                if (saved == null) return;
                var dark = saved == "dark";
                if (dark == IsDark) return;
            }
            SetTheme(saved == "dark", persist: false);
        }

        private static string? ReadThemeFile()
        {
            try
            {
                var path = ThemeFilePath;
                if (!File.Exists(path)) return null;
                var text = File.ReadAllText(path, System.Text.Encoding.UTF8);
                var m = Regex.Match(text, "\"theme\"\\s*:\\s*\"(light|dark)\"");
                return m.Success ? m.Groups[1].Value : null;
            }
            catch { return null; }
        }

        private static void PersistTheme(string theme)
        {
            try
            {
                var path = ThemeFilePath;
                Directory.CreateDirectory(Path.GetDirectoryName(path)!);
                var tmp = path + ".tmp";
                File.WriteAllText(tmp, "{\"theme\":\"" + theme + "\"}", new System.Text.UTF8Encoding(false));
                if (File.Exists(path)) File.Delete(path);
                File.Move(tmp, path);
            }
            catch { }
        }

        private static ResourceDictionary BuildDictionary()
        {
            var d = new ResourceDictionary();
            foreach (var hex in PaletteColors)
            {
                d["B_" + hex] = new SolidColorBrush(IsDark ? DarkBackground(hex) : FromHex(hex));
                d["T_" + hex] = new SolidColorBrush(IsDark ? DarkForeground(hex) : FromHex(hex));
                d["E_" + hex] = new SolidColorBrush(IsDark ? DarkBorder(hex) : FromHex(hex));
            }
            // Dedicated warning red: stays clearly red in both themes.
            d["AlertRed"] = new SolidColorBrush(IsDark
                ? System.Windows.Media.Color.FromRgb(0xFF, 0x8F, 0x7B)
                : System.Windows.Media.Color.FromRgb(0xB4, 0x3C, 0x2E));
            return d;
        }

        // ---- colors used by code-behind generated cards/labels ----------------

        /// <summary>Generic polarity-aware mapping for code-created labels, cards,
        /// badges and detail rows. Light backgrounds become dark surfaces; dark
        /// text and accent colors become light.</summary>
        public static Color Color(int r, int g, int b)
        {
            var c = System.Windows.Media.Color.FromRgb((byte)r, (byte)g, (byte)b);
            if (!IsDark) return c;
            return Luminance(c) > 0.65 ? DarkBackground(c) : DarkForeground(c);
        }

        public static Color ColorFromHex(string hex)
        {
            var c = FromHex(hex);
            return IsDark && Luminance(c) > 0.65 ? DarkBackground(c) : (IsDark ? DarkForeground(c) : c);
        }

        public static SolidColorBrush Brush(string hex)
        {
            var c = FromHex(hex);
            if (!IsDark) return new SolidColorBrush(c);
            return new SolidColorBrush(Luminance(c) > 0.65 ? DarkBackground(c) : DarkForeground(c));
        }

        // ---- role-specific mapping for XAML dynamic resources ------------------

        private static Color DarkBackground(string hex) => DarkBackground(FromHex(hex));
        private static Color DarkForeground(string hex) => DarkForeground(FromHex(hex));
        private static Color DarkBorder(string hex) => DarkBorder(FromHex(hex));

        private static Color DarkBackground(Color c)
        {
            Hsl(c, out var h, out var s, out var l, out var ch);
            if (l > 0.62)
            {
                var tinted = ch >= 45 || (ch >= 16 && (h < 0.06 || h > 0.74 || (h > 0.20 && h < 0.45)));
                if (!tinted) return FromHsl(0.52, 0.30, 0.12 + (l - 0.62) * 0.10);
                return FromHsl(h, Math.Min(0.55, ch / 255.0), Math.Max(0.16, Math.Min(0.26, 0.16 + (l - 0.62) * 0.18)));
            }
            if (ch > 40) return FromHsl(h, Math.Min(0.55, ch / 255.0 * 0.8), Math.Max(0.17, l * 0.62));
            return FromHsl(0.52, 0.25, Math.Max(0.12, l * 0.55));
        }

        private static Color DarkForeground(Color c)
        {
            Hsl(c, out var h, out _, out var l, out var ch);
            if (l > 0.82) return FromHsl(h, Math.Min(0.25, ch / 255.0), 0.93);
            if (ch < 22) return FromHsl(0.52, 0.12, l < 0.35 ? 0.86 : 0.78);
            return FromHsl(h, Math.Min(0.65, ch / 255.0), Math.Max(0.68, Math.Min(0.86, 1.0 - l * 0.35)));
        }

        private static Color DarkBorder(Color c)
        {
            Hsl(c, out var h, out _, out var l, out var ch);
            if (l > 0.55)
            {
                if (ch >= 35) return FromHsl(h, Math.Min(0.5, ch / 255.0), 0.34);
                return FromHsl(0.52, 0.30, 0.30);
            }
            return FromHsl(0.52, 0.22, 0.58);
        }

        // ---- HSL helpers ------------------------------------------------------

        private static void Hsl(Color c, out double h, out double s, out double l, out double chroma)
        {
            var r = c.R / 255.0;
            var g = c.G / 255.0;
            var b = c.B / 255.0;
            var max = Math.Max(r, Math.Max(g, b));
            var min = Math.Min(r, Math.Min(g, b));
            chroma = (max - min) * 255.0;
            l = (max + min) / 2.0;
            if (max - min < 1e-9) { h = 0; s = 0; return; }
            var d = max - min;
            s = l > 0.5 ? d / (2.0 - max - min) : d / (max + min);
            if (max == r) h = ((g - b) / d + (g < b ? 6 : 0)) / 6.0;
            else if (max == g) h = ((b - r) / d + 2) / 6.0;
            else h = ((r - g) / d + 4) / 6.0;
        }

        private static Color FromHsl(double h, double s, double l)
        {
            h = ((h % 1.0) + 1.0) % 1.0;
            s = Math.Max(0, Math.Min(1, s));
            l = Math.Max(0, Math.Min(1, l));
            if (s < 1e-9)
            {
                var v = (byte)Math.Round(l * 255.0);
                return System.Windows.Media.Color.FromRgb(v, v, v);
            }
            var q = l < 0.5 ? l * (1 + s) : l + s - l * s;
            var p = 2 * l - q;
            static double F(double t, double p, double q)
            {
                if (t < 0) t += 1;
                if (t > 1) t -= 1;
                if (t < 1.0 / 6) return p + (q - p) * 6 * t;
                if (t < 0.5) return q;
                if (t < 2.0 / 3) return p + (q - p) * (2.0 / 3 - t) * 6;
                return p;
            }
            return System.Windows.Media.Color.FromRgb(
                (byte)Math.Round(F(h + 1.0 / 3, p, q) * 255.0),
                (byte)Math.Round(F(h, p, q) * 255.0),
                (byte)Math.Round(F(h - 1.0 / 3, p, q) * 255.0));
        }

        private static Color FromHex(string hex)
        {
            hex = (hex ?? "").Trim().TrimStart('#');
            if (hex.Length == 8) hex = hex.Substring(2);
            if (hex.Length != 6) return Colors.Transparent;
            return System.Windows.Media.Color.FromRgb(
                Convert.ToByte(hex.Substring(0, 2), 16),
                Convert.ToByte(hex.Substring(2, 2), 16),
                Convert.ToByte(hex.Substring(4, 2), 16));
        }

        private static double Luminance(Color c)
            => (0.2126 * c.R + 0.7152 * c.G + 0.0722 * c.B) / 255.0;
    }
}
