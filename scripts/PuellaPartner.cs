using System;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Windows.Forms;

[assembly: AssemblyTitle("Puella Partner")]
[assembly: AssemblyProduct("Puella Partner")]
[assembly: AssemblyVersion("0.1.0.0")]

internal static class PuellaPartner
{
    [STAThread]
    private static int Main()
    {
        string runtime = Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "runtime");
        string python = Path.Combine(runtime, "pythonw.exe");
        if (!File.Exists(python) || !File.Exists(Path.Combine(runtime, @"app\normal\partner.py")))
            return Report("ZIP をすべて展開し、runtime フォルダーの隣にある PuellaPartner.exe を開いてください。");
        foreach (string dll in new[] { "msvcp140.dll", "msvcp140_1.dll", "msvcp140_2.dll" })
            if (!File.Exists(Path.Combine(Environment.SystemDirectory, dll)))
                return Report("Microsoft Visual C++ ランタイム (x64) が必要です。README.txt の公式配布先を確認してください。");
        try
        {
            var start = new ProcessStartInfo(python, "-I -B -X utf8 -m app.normal.partner");
            start.WorkingDirectory = runtime;
            start.UseShellExecute = false;
            start.EnvironmentVariables["QT_PLUGIN_PATH"] = Path.Combine(runtime, @"PySide6\plugins");
            start.EnvironmentVariables.Remove("QT_QPA_PLATFORM_PLUGIN_PATH");
            using (var child = Process.Start(start))
            {
                child.WaitForExit();
                if (child.ExitCode != 0 && child.ExitCode != 2)
                    return Report("Puella Partner を実行できませんでした。README.txt の「起動できないとき」をご確認ください。");
                return child.ExitCode;
            }
        }
        catch (System.ComponentModel.Win32Exception)
        {
            return Report("Puella Partner を起動できません。展開先と runtime 内のファイルを確認してください。");
        }
    }

    private static int Report(string message)
    {
        MessageBox.Show(message, "Puella Partner", MessageBoxButtons.OK, MessageBoxIcon.Error);
        return 1;
    }
}
