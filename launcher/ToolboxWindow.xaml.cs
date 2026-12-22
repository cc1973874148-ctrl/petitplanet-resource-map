using System;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Input;
using System.Windows.Media;

namespace ResourceMapLauncher
{
    public partial class ToolboxWindow : Window
    {
        private readonly string _root;
        private readonly Action _openSettings;
        private readonly Func<Task<int?>> _getServicePid;

        public ToolboxWindow(string root, Action openSettings, Func<Task<int?>> getServicePid)
        {
            InitializeComponent();
            WindowFrame.AddRoundedFrame(this, Root, "E_DCC9A7");
            _root = root;
            _openSettings = openSettings;
            _getServicePid = getServicePid;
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

        private void Settings_Click(object sender, RoutedEventArgs e) => _openSettings?.Invoke();

        private void Codex_Click(object sender, RoutedEventArgs e)
        {
            var win = new CodexWindow(_root, _getServicePid);
            try { win.Owner = this; } catch { }
            win.Show();
        }

        private void Recipe_Click(object sender, RoutedEventArgs e)
        {
            var win = new RecipeWindow(_root);
            try { win.Owner = this; } catch { }
            win.Show();
        }
    }
}
