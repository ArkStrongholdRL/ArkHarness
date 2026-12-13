using System;
using System.Diagnostics;
using System.IO;
using System.Windows.Forms;

class ArkHarness {
    [STAThread]
    static int Main(string[] args) {
        bool smoke = args.Length == 1 && args[0] == "--smoke";
        string root = AppDomain.CurrentDomain.BaseDirectory;
        try {
            var start = new ProcessStartInfo(Path.Combine(root, "runtime", "pythonw.exe"),
                "-B -X utf8 -m tools.launcher" + (smoke ? " --smoke" : ""));
            start.UseShellExecute = false;
            start.WorkingDirectory = root;
            start.CreateNoWindow = true;
            start.EnvironmentVariables["PATH"] = Path.Combine(root, "runtime") + ";" + Environment.GetEnvironmentVariable("PATH");
            start.EnvironmentVariables.Remove("ARK_HARNESS_CONFIG");
            string logs = Path.Combine(root, "logs");
            Directory.CreateDirectory(logs);
            start.RedirectStandardError = true;
            using (var child = Process.Start(start)) {
                string error = child.StandardError.ReadToEnd();
                child.WaitForExit();
                if (child.ExitCode != 0) {
                    File.WriteAllText(Path.Combine(logs, "startup.log"), error);
                    if (!smoke) MessageBox.Show("启动失败，请检查 logs\\startup.log。", "ArkHarness");
                }
                return child.ExitCode;
            }
        } catch (Exception e) {
            if (!smoke) MessageBox.Show(e.Message, "ArkHarness");
            return 1;
        }
    }
}
