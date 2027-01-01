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
            string envFile = Path.Combine(root, ".env");
            bool dev = File.Exists(envFile) && Array.Exists(File.ReadAllLines(envFile),
                line => line.Trim() == "ARK_HARNESS_DEV=1");
            string pythonDir = Path.Combine(root, "runtime");
            if (dev || !File.Exists(Path.Combine(pythonDir, "pythonw.exe"))) {
                dev = true;
                pythonDir = Path.Combine(root, ".venv", "Scripts");
                if (!File.Exists(Path.Combine(pythonDir, "pythonw.exe")))
                    throw new FileNotFoundException("请在项目根目录执行 uv sync --locked 初始化开发环境。");
            }
            var start = new ProcessStartInfo(Path.Combine(pythonDir, "pythonw.exe"),
                "-B -X utf8 -m tools.bootstrap" + (smoke ? " --smoke" : ""));
            start.UseShellExecute = false;
            start.WorkingDirectory = root;
            start.CreateNoWindow = true;
            start.EnvironmentVariables["PATH"] = pythonDir + ";" + Environment.GetEnvironmentVariable("PATH");
            start.EnvironmentVariables["ARK_HARNESS_DEV"] = dev ? "1" : "0";
            start.EnvironmentVariables.Remove("ARK_HARNESS_CONFIG");
            string logs = Path.Combine(root, "logs");
            Directory.CreateDirectory(logs);
            start.RedirectStandardError = true;
            start.StandardErrorEncoding = System.Text.Encoding.UTF8;
            using (var child = Process.Start(start)) {
                string error = child.StandardError.ReadToEnd();
                child.WaitForExit();
                if (child.ExitCode != 0) {
                    File.WriteAllText(Path.Combine(logs, "startup.log"), error);
                    if (!smoke) {
                        string[] lines = error.Trim().Split('\n');
                        MessageBox.Show("ArkHarness 已停止。" + lines[lines.Length - 1].Trim() + "\n\n详情见 logs\\startup.log。", "ArkHarness");
                    }
                }
                return child.ExitCode;
            }
        } catch (Exception e) {
            if (!smoke) MessageBox.Show(e.Message, "ArkHarness");
            return 1;
        }
    }
}
