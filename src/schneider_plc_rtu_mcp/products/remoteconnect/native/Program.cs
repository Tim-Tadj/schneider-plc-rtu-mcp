// RemoteConnect native bridge, protocol v2: entry point, assembly resolution and watchdog.
//
// One request arrives as a JSON object on stdin; every response is one JSON
// object per stdout line (see Protocol.cs). Console.Out is redirected to stderr
// before any vendor code runs, so vendor chatter cannot corrupt the protocol.
// This class must not mention vendor types: the CLR resolves them when a method
// that uses them is compiled, and the resolver below is registered first.
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Runtime.CompilerServices;
using System.Runtime.InteropServices;
using System.Threading;

internal static class Program
{
    internal static string Install;
    internal static readonly List<string> ResolveDirectories = new List<string>();
    internal static int ExitCode;

    [STAThread]
    public static int Main(string[] argv)
    {
        Protocol.Init();
        if (argv.Length != 0)
        {
            Protocol.Error("bad_request", "Command-line arguments are not accepted; send the request as JSON on stdin.", null);
            return 2;
        }
        Request request;
        try
        {
            request = Protocol.Read();
        }
        catch (BridgeException exc)
        {
            Protocol.Error(exc.Code, exc.Message, exc.Detail);
            return exc.ExitCode;
        }
        Watchdog.Start(request.TimeoutSeconds);
        int code;
        try
        {
            Install = request.HostString("install");
            if (String.IsNullOrEmpty(Install) || !Directory.Exists(Install))
                throw new BridgeException("bad_request", "host.install must name the RemoteConnect installation directory.", null, 2);
            ResolveDirectories.Add(Path.Combine(Install, @"Modules\FdtDtmContainerSample"));
            ResolveDirectories.Add(Install);
            ResolveDirectories.Add(Path.Combine(Install, @"CBS\FDTDTM"));
            foreach (string directory in request.HostStrings("resolve_dirs"))
                if (!String.IsNullOrEmpty(directory)) ResolveDirectories.Add(directory);
            AppDomain.CurrentDomain.AssemblyResolve += Resolve;
            if (request.HostBool("trace_exceptions")) TraceFirstChanceExceptions();
            Environment.CurrentDirectory = Install;
            DialogPolicy.Configure(request.Dialogs);
            CbtHook.Install();
            code = Dispatch(request);
        }
        catch (Exception raw)
        {
            Exception exc = raw;
            while (exc is TargetInvocationException && exc.InnerException != null) exc = exc.InnerException;
            BridgeException known = exc as BridgeException;
            Dictionary<string, object> unexpected = DialogPolicy.Unexpected;
            if (unexpected != null && (known == null || known.Code != "unexpected_dialog"))
            {
                // A declined dialog usually surfaces later as a vendor failure; report the cause.
                unexpected["subsequent_error"] = exc.GetType().Name + ": " + exc.Message;
                Protocol.Error("unexpected_dialog", DialogPolicy.Describe(unexpected), unexpected);
                code = 5;
            }
            else if (known != null)
            {
                Protocol.Error(known.Code, known.Message, known.Detail);
                code = known.ExitCode;
            }
            else
            {
                Console.Error.WriteLine(exc);
                Dictionary<string, object> detail = new Dictionary<string, object>();
                detail["type"] = exc.GetType().FullName;
                Protocol.Error("failed", exc.Message, detail);
                code = 1;
            }
        }
        finally
        {
            CbtHook.Uninstall();
        }
        Console.Error.Flush();
        Environment.Exit(code);
        return code;
    }

    [MethodImpl(MethodImplOptions.NoInlining)]
    private static int Dispatch(Request request)
    {
        ExitCode = 0;
        Dictionary<string, object> result;
        switch (request.Verb)
        {
            case "create": result = ConfigTransfer.Create(request); break;
            case "export": result = ConfigTransfer.Export(request); break;
            case "import": result = ConfigTransfer.Import(request); break;
            case "online": result = Online.Run(request); break;
            case "comm": result = Comm.Run(request); break;
            case "diagnose": result = Diagnose.Run(request); break;
            default: throw new BridgeException("bad_request", "Unknown verb: " + request.Verb, null, 2);
        }
        DialogPolicy.ThrowIfAborted();
        result["verb"] = request.Verb;
        Protocol.Result(result);
        return ExitCode;
    }

    private static Assembly Resolve(object sender, ResolveEventArgs args)
    {
        string name = new AssemblyName(args.Name).Name + ".dll";
        if (name.IndexOfAny(Path.GetInvalidFileNameChars()) >= 0 || Path.GetFileName(name) != name)
            return null;
        foreach (string directory in ResolveDirectories)
        {
            string path = Path.Combine(directory, name);
            if (File.Exists(path)) return Assembly.LoadFrom(path);
        }
        return null;
    }

    private static void TraceFirstChanceExceptions()
    {
        AppDomain.CurrentDomain.FirstChanceException += delegate(object s, System.Runtime.ExceptionServices.FirstChanceExceptionEventArgs e)
        {
            try
            {
                Console.Error.WriteLine("first_chance=" + e.Exception.GetType().FullName + ": " +
                    (e.Exception.Message ?? "").Replace('\r', ' ').Replace('\n', ' '));
            }
            catch { }
        };
    }
}

// Ends the process with a timeout error line if the request outlives timeout_s.
// The host enforces its own, longer deadline and kills the process tree.
internal static class Watchdog
{
    [DllImport("kernel32.dll")]
    private static extern IntPtr GetCurrentProcess();

    [DllImport("kernel32.dll", SetLastError = true)]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static extern bool TerminateProcess(IntPtr process, uint exitCode);

    public const int TimeoutExitCode = 6;

    public static void Start(double seconds)
    {
        if (seconds <= 0) return;
        int milliseconds = seconds * 1000 > Int32.MaxValue ? Int32.MaxValue : (int)(seconds * 1000);
        Thread thread = new Thread(delegate()
        {
            Thread.Sleep(milliseconds);
            Dictionary<string, object> detail = new Dictionary<string, object>();
            detail["timeout_s"] = seconds;
            Protocol.Error("timeout", "The bridge exceeded its timeout of " + seconds + " s and was terminated.", detail);
            try { Console.Error.Flush(); } catch { }
            TerminateProcess(GetCurrentProcess(), TimeoutExitCode);
        });
        thread.IsBackground = true;
        thread.Name = "bridge-watchdog";
        thread.Start();
    }
}
