// llm-wiki.exe: `manage.py app` of the folder it lies in, run by the Python in runtime\ inside this process, so that
// Windows shows one program with this name and icon, and no console. tools/build_exe.py makes both; all that can change
// is in Python. It says something only when Python cannot.
using System;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Windows.Forms;

[assembly: AssemblyTitle("LLM 위키")]           // the name Windows shows for the program
[assembly: AssemblyProduct("llm-wiki")]

static class Program
{
    const string Misplaced = "llm-wiki.exe는 manage.py와 runtime 폴더가 있는 폴더에서만 실행됩니다.\n\n"
        + "실행 파일만 옮겼으면 원래 폴더로 돌려 놓고, 바탕 화면에는 바로 가기를 만듭니다.\n"
        + "runtime 폴더가 없으면 그 폴더에서 python -s -B tools\\build_exe.py를 실행합니다.";
    const string Failed = "위키가 오류로 끝났습니다.\n\n"
        + "llm-wiki 폴더에서 이 명령을 실행하면 이유가 표시됩니다.\nruntime\\python.exe -s -B manage.py app";
    const string SayFailed = "--say-failed";
    const int Told = 3;                         // wikiview/app.py: a message box has said why

    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    static extern IntPtr LoadLibraryEx(string file, IntPtr reserved, uint flags);

    [DllImport("python314.dll", CallingConvention = CallingConvention.Cdecl)]
    static extern int Py_Main(
        int count, [MarshalAs(UnmanagedType.LPArray, ArraySubType = UnmanagedType.LPWStr)] string[] args);

    [STAThread]
    static int Main(string[] args)
    {
        if (args.Length == 1 && args[0] == SayFailed) return Say(Failed);
        string home = AppDomain.CurrentDomain.BaseDirectory, runtime = Path.Combine(home, "runtime");
        string manage = Path.Combine(home, "manage.py");
        // 8: with the DLLs beside it. Loaded by its path, it is the one that Py_Main is then found in
        IntPtr python = LoadLibraryEx(Path.Combine(runtime, "python314.dll"), IntPtr.Zero, 8);
        if (!File.Exists(manage) || python == IntPtr.Zero) return Say(Misplaced);
        // another Python's, which this one and its children would load
        Environment.SetEnvironmentVariable("PYTHONHOME", null);
        Environment.SetEnvironmentVariable("PYTHONPATH", null);
        string[] start = { Path.Combine(runtime, "pythonw.exe"), "-s", "-B", manage, "app" };
        string[] all = new string[start.Length + args.Length];
        start.CopyTo(all, 0);
        args.CopyTo(all, start.Length);
        // a Python that cannot start ends the process here, and .NET soon ends a message box of a process that ends
        bool returned = false;
        AppDomain.CurrentDomain.ProcessExit += delegate {
            if (!returned) Process.Start(Application.ExecutablePath, SayFailed);
        };
        int code = Py_Main(all.Length, all);
        returned = true;
        return code == 0 || code == Told ? code : Say(Failed);
    }

    static int Say(string text)
    {
        MessageBox.Show(text, "LLM 위키", MessageBoxButtons.OK, MessageBoxIcon.Error);
        return 1;
    }
}
