using System.Collections.Generic;
using System.Runtime.Serialization;
using System.Windows.Media;

namespace ResourceMapLauncher
{
    [DataContract]
    public class CodexCatalogFile
    {
        [DataMember(Name = "count")] public int count { get; set; }
        [DataMember(Name = "entries")] public List<CodexCatalogEntry>? entries { get; set; }
    }

    [DataContract]
    public class CodexCatalogEntry
    {
        [DataMember(Name = "config_id")] public string? config_id { get; set; }
        [DataMember(Name = "name")] public string? name { get; set; }
        [DataMember(Name = "category")] public string? category { get; set; }
        [DataMember(Name = "quality")] public string? quality { get; set; }
        [DataMember(Name = "icon")] public string? icon { get; set; }
        [DataMember(Name = "level_label")] public string? level_label { get; set; }
        [DataMember(Name = "region")] public string? region { get; set; }
        [DataMember(Name = "location")] public string? location { get; set; }
        [DataMember(Name = "spawn_area")] public string? spawn_area { get; set; }
        [DataMember(Name = "spawn_galaxy")] public string? spawn_galaxy { get; set; }
        [DataMember(Name = "spawn_time")] public string? spawn_time { get; set; }
        [DataMember(Name = "spawn_weather")] public string? spawn_weather { get; set; }
        [DataMember(Name = "spawn_season")] public string? spawn_season { get; set; }
    }

    [DataContract]
    public class CodexCaptureResponse
    {
        [DataMember(Name = "ok")] public bool ok { get; set; }
        [DataMember(Name = "configs")] public int configs { get; set; }
        [DataMember(Name = "unlocked")] public int unlocked { get; set; }
        [DataMember(Name = "error")] public string? error { get; set; }
        [DataMember(Name = "error_summary")] public string? error_summary { get; set; }
    }

    public class CodexItem
    {
        public string ConfigId { get; set; } = "";
        public string Name { get; set; } = "";
        public string Category { get; set; } = "";
        public string Quality { get; set; } = "";
        public string LevelLabel { get; set; } = "";
        public string Region { get; set; } = "";
        public string Location { get; set; } = "";
        public string SpawnArea { get; set; } = "";
        public string SpawnGalaxy { get; set; } = "";
        public string SpawnTime { get; set; } = "";
        public string SpawnWeather { get; set; } = "";
        public string SpawnSeason { get; set; } = "";
        public ImageSource? Icon { get; set; }
        public int MaxStars { get; set; }

        public string CategoryLabel => Category == "fish" ? "鱼类" : Category == "insect" ? "昆虫" : Category == "coast" ? "海岸生物" : Category;
        public string QualityLabel => Quality == "white" ? "白色品质" : Quality == "purple" ? "紫色品质" : Quality == "gold" ? "金色品质" : "品质未知";
        public Color QualityColor => Quality == "gold" ? ThemeManager.Color(0xB5, 0x83, 0x1D) : Quality == "purple" ? ThemeManager.Color(0x8A, 0x4F, 0xA0) : ThemeManager.Color(0x92, 0x7E, 0x5A);
        public Color QualityTint => Quality == "gold" ? ThemeManager.Color(0xFB, 0xF0, 0xD2) : Quality == "purple" ? ThemeManager.Color(0xF1, 0xE5, 0xF5) : ThemeManager.Color(0xF3, 0xEC, 0xDD);
    }

    public class CodexCard
    {
        public string Name { get; set; } = "";
        public string CategoryLabel { get; set; } = "";
        public string QualityLabel { get; set; } = "";
        public string LevelLabel { get; set; } = "";
        public string Region { get; set; } = "";
        public string Location { get; set; } = "";
        public string SpawnArea { get; set; } = "";
        public string SpawnGalaxy { get; set; } = "";
        public string SpawnTime { get; set; } = "";
        public string SpawnWeather { get; set; } = "";
        public string SpawnSeason { get; set; } = "";
        public string StarText { get; set; } = "";
        public string StarLabel { get; set; } = "";
        public string StateBadge { get; set; } = "";
        public ImageSource? Icon { get; set; }
        public double IconOpacity { get; set; } = 1.0;
        public Brush QualityBrush { get; set; } = Brushes.Gray;
        public Brush IconBackground { get; set; } = Brushes.Transparent;
        public Brush BadgeBackground { get; set; } = Brushes.Transparent;
        public Brush BadgeForeground { get; set; } = Brushes.Gray;
        public Brush CardBackground { get; set; } = Brushes.Transparent;
        public Brush CardBorder { get; set; } = Brushes.Transparent;
    }
}
