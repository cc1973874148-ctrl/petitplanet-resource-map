using System;
using System.ComponentModel;
using System.Diagnostics;
using System.IO;
using System.Security.Principal;
using System.Windows;

namespace ResourceMapLauncher
{
    internal static class StartupPermissions
    {
        internal const string Handoff = "--permission-restart";

        internal enum Result { Ordinary, Elevated, Restarted, Cancelled, Failed, Exit }

        internal static bool IsAdministrator()
        {
            try
            {
                using var user = WindowsIdentity.GetCurrent();
                return new WindowsPrincipal(user).IsInRole(WindowsBuiltInRole.Administrator);
            }
            catch (SystemException) { return false; }
        }

        // Never take an executable name, a script, or arguments from a caller.
        internal static ProcessStartInfo RestartInfo()
        {
            using var current = Process.GetCurrentProcess();
            string exe = current.MainModule?.FileName ?? throw new InvalidOperationException();
            return new ProcessStartInfo(exe, Handoff)
            {
                WorkingDirectory = Path.GetDirectoryName(exe),
                UseShellExecute = true,
                Verb = "runas"
            };
        }

        internal static Result Choose(bool elevated, bool handoff,
            Func<MessageBoxResult> ask, Func<bool> restart)
        {
            if (elevated) return Result.Elevated;
            // Never ask a second time if Windows launched the new copy without elevation.
            if (handoff) return Result.Failed;
            switch (ask())
            {
                case MessageBoxResult.No: return Result.Ordinary;
                case MessageBoxResult.Yes: break;
                default: return Result.Exit;
            }
            try { return restart() ? Result.Restarted : Result.Failed; }
            catch (Win32Exception ex) when (ex.NativeErrorCode == 1223) { return Result.Cancelled; }
            catch (SystemException) { return Result.Failed; }
        }

        internal static Result Prompt(bool handoff) => Choose(IsAdministrator(), handoff,
            () => MessageBox.Show(
                "是否以管理员身份重新启动地图？\n\n" +
                "如果游戏已使用管理员权限，普通权限的地图可能会被拒绝访问。\n" +
                "仅在信任整个解压包且确有需要时选择「是」，并核对 Windows 的确认提示。\n\n" +
                "选「否」使用普通权限，选「取消」退出。启动服务仍需单独确认。",
                "星布谷地资源地图 · 选择运行权限", MessageBoxButton.YesNoCancel,
                MessageBoxImage.Question, MessageBoxResult.No),
            () =>
            {
                using var next = Process.Start(RestartInfo());
                return next != null;
            });
    }
}
