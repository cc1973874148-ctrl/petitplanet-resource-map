using System;
using System.Windows;
using System.Windows.Input;
using System.Windows.Media;

namespace ResourceMapLauncher
{
    public partial class SettingsWindow : Window
    {
        private readonly Action _showAnnouncement;
        private readonly Action _openRepository;
        private readonly Action _showHotkeys;
        private readonly Action _openLog;
        private readonly Action _exportDiagnostics;

        public SettingsWindow(Action showAnnouncement, Action openRepository, Action showHotkeys, Action openLog, Action exportDiagnostics)
        {
            InitializeComponent();
            WindowFrame.AddRoundedFrame(this, Root, "E_DCC9A7");
            _showAnnouncement = showAnnouncement;
            _openRepository = openRepository;
            _showHotkeys = showHotkeys;
            _openLog = openLog;
            _exportDiagnostics = exportDiagnostics;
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
        private void Announcement_Click(object sender, RoutedEventArgs e) => _showAnnouncement?.Invoke();
        private void Repository_Click(object sender, RoutedEventArgs e) => _openRepository?.Invoke();
        private void Hotkey_Click(object sender, RoutedEventArgs e) => _showHotkeys?.Invoke();
        private void Log_Click(object sender, RoutedEventArgs e) => _openLog?.Invoke();
        private void Diagnostics_Click(object sender, RoutedEventArgs e) => _exportDiagnostics?.Invoke();
    }
}
