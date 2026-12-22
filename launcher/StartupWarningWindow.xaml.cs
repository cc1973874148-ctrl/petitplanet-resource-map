using System;
using System.ComponentModel;
using System.Windows;
using System.Windows.Media;
using System.Windows.Threading;

namespace ResourceMapLauncher
{
    public partial class StartupWarningWindow : Window
    {
        private readonly DispatcherTimer _timer;
        private DateTime _deadline;
        private bool _allowClose;
        private bool _ready;

        public StartupWarningWindow()
        {
            InitializeComponent();
            _timer = new DispatcherTimer { Interval = TimeSpan.FromMilliseconds(150) };
            _timer.Tick += Timer_Tick;
            // SizeToContent changes Root's height independently of the initial
            // window layout; keep the rounded clip in sync with the final size.
            Root.SizeChanged += (_, __) => UpdateClip();
        }

        private void Window_Loaded(object sender, RoutedEventArgs e)
        {
            _deadline = DateTime.UtcNow.AddSeconds(5);
            UpdateCountdown();
            _timer.Start();
        }

        private void Timer_Tick(object? sender, EventArgs e)
        {
            UpdateCountdown();
        }

        private void UpdateCountdown()
        {
            var remaining = (int)Math.Ceiling((_deadline - DateTime.UtcNow).TotalSeconds);
            if (remaining > 0)
            {
                ContinueButton.Content = "继续启动（" + remaining + "）";
                CountdownHint.Text = "请阅读完整说明。继续启动将在 " + remaining + " 秒后可用。";
                return;
            }
            _ready = true;
            ContinueButton.IsEnabled = true;
            ContinueButton.Content = "继续启动";
            CountdownHint.Text = "如已理解并接受以上风险，可点击“继续启动”。";
            _timer.Stop();
        }

        private void Window_SizeChanged(object sender, SizeChangedEventArgs e) => UpdateClip();
        private void Window_ContentRendered(object? sender, EventArgs e) => UpdateClip();

        private void UpdateClip()
        {
            if (Root != null && Root.ActualWidth > 0 && Root.ActualHeight > 0)
                Root.Clip = new RectangleGeometry(new Rect(0, 0, Root.ActualWidth, Root.ActualHeight), 15.5, 15.5);
        }

        private void Window_Closing(object? sender, CancelEventArgs e)
        {
            // Closing via Alt+F4 or any external path is not allowed; only the
            // two explicit buttons can finish this dialog.
            if (!_allowClose) e.Cancel = true;
        }

        private void Cancel_Click(object sender, RoutedEventArgs e)
        {
            _allowClose = true;
            _timer.Stop();
            DialogResult = false;
        }

        private void Continue_Click(object sender, RoutedEventArgs e)
        {
            if (!_ready || !ContinueButton.IsEnabled) return;
            _allowClose = true;
            _timer.Stop();
            DialogResult = true;
        }

        protected override void OnClosed(EventArgs e)
        {
            _timer.Stop();
            base.OnClosed(e);
        }
    }
}
