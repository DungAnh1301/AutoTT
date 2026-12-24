using System;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Windows.Forms;

[assembly: AssemblyTitle("AutoTT Studio")]
[assembly: AssemblyDescription("AutoTT Studio — YouTube Channel to TikTok Turbo")]
[assembly: AssemblyConfiguration("Release")]
[assembly: AssemblyCompany("AutoTT Pro")]
[assembly: AssemblyProduct("AutoTT Studio v1.3")]
[assembly: AssemblyCopyright("Copyright © 2026 AutoTT Studio")]
[assembly: AssemblyVersion("1.3.0.0")]
[assembly: AssemblyFileVersion("1.3.0.0")]

namespace AutoTTLauncher
{
    internal static class Program
    {
        [DllImport("shell32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        private static extern int SetCurrentProcessExplicitAppUserModelID(string AppID);

        [STAThread]
        private static int Main(string[] args)
        {
            try
            {
                SetCurrentProcessExplicitAppUserModelID("DungAnh.AutoTT.Studio.13");
            }
            catch { }

            // Thư mục chứa file AutoTT.exe (hoạt động ở bất kỳ ổ đĩa/thư mục nào)
            string appRoot = AppDomain.CurrentDomain.BaseDirectory.TrimEnd(Path.DirectorySeparatorChar);
            string mainPy = Path.Combine(appRoot, "main.py");

            // 1. Ưu tiên chạy trực tiếp qua pythonw.exe khi chạy từ mã nguồn
            string localApp = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
            string[] pyCandidates = new string[]
            {
                Path.Combine(localApp, @"Programs\Python\Python313\pythonw.exe"),
                Path.Combine(localApp, @"Programs\Python\Python312\pythonw.exe"),
                Path.Combine(localApp, @"Programs\Python\Python311\pythonw.exe"),
                @"C:\Python313\pythonw.exe",
                @"C:\Python312\pythonw.exe",
                @"C:\Python311\pythonw.exe"
            };

            if (File.Exists(mainPy))
            {
                foreach (string pyw in pyCandidates)
                {
                    if (File.Exists(pyw))
                    {
                        return StartDetached(pyw, "\"" + mainPy + "\"", appRoot);
                    }
                }
            }

            // 2. Dự phòng chạy bản đóng gói PyInstaller đặt cạnh launcher
            string[] exeFallbacks = new string[]
            {
                Path.Combine(appRoot, @"dist\AutoTT\AutoTT.exe"),
                Path.Combine(appRoot, @"release_v12\AutoTT\AutoTT.exe"),
                Path.Combine(appRoot, @"release\AutoTT\AutoTT.exe"),
                Path.Combine(appRoot, @"AutoTT\AutoTT.exe")
            };

            foreach (string exePath in exeFallbacks)
            {
                if (File.Exists(exePath))
                {
                    return StartDetached(exePath, "", Path.GetDirectoryName(exePath));
                }
            }

            MessageBox.Show(
                "Không tìm thấy main.py hoặc bản AutoTT đóng gói trong thư mục:\n" + appRoot +
                "\n\nHãy chạy install.bat trước hoặc giải nén đầy đủ bản portable.",
                "AutoTT Studio",
                MessageBoxButtons.OK,
                MessageBoxIcon.Error
            );
            return 1;
        }

        private static int StartDetached(string fileName, string arguments, string workingDir)
        {
            try
            {
                ProcessStartInfo psi = new ProcessStartInfo
                {
                    FileName = fileName,
                    Arguments = arguments,
                    WorkingDirectory = workingDir,
                    UseShellExecute = true
                };
                Process.Start(psi);
                return 0;
            }
            catch (Exception ex)
            {
                MessageBox.Show(
                    "Không thể khởi động AutoTT Studio:\n" + ex.Message,
                    "AutoTT Studio",
                    MessageBoxButtons.OK,
                    MessageBoxIcon.Error
                );
                return 1;
            }
        }
    }
}
