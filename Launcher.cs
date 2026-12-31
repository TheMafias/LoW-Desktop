using System;
using System.Diagnostics;
using System.IO;
using System.Windows.Forms;
using System.Reflection;
[assembly: AssemblyTitle("Lords of War")]
[assembly: AssemblyVersion("0.1.49.0")]
[assembly: AssemblyFileVersion("0.1.49.0")]
[assembly: AssemblyInformationalVersion("0.1.49")]

internal static class Launcher {
    [STAThread]
    static int Main(string[] args) {
        string root = AppDomain.CurrentDomain.BaseDirectory;
        string python = Path.Combine(root, @"runtime\pythonw.exe");
        try {
            if (!File.Exists(python) || !File.Exists(Path.Combine(root, "desktop.py"))) {
                if (MessageBox.Show("Game files are missing. Download the Windows x64 Launcher ZIP from Releases and extract the entire folder.\n\nOpen the download page?", "Lords of War", MessageBoxButtons.YesNo, MessageBoxIcon.Warning) == DialogResult.Yes)
                    Process.Start("https://github.com/TheMafias/LoW-Desktop/releases/latest");
                return 1;
            }
            string options = "-E -s -B desktop.py";
            if (Array.IndexOf(args, "--compatibility") >= 0 || (Control.ModifierKeys & Keys.Shift) != 0)
                options += " --compatibility";
            using (Process.Start(new ProcessStartInfo(python, options) {
                WorkingDirectory = root, UseShellExecute = false
            })) {}
            return 0;
        } catch (Exception error) {
            MessageBox.Show(error.Message, "Lords of War", MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 1;
        }
    }
}
