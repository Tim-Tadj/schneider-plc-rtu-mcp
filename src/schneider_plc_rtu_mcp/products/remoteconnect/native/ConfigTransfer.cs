// Offline configuration transfer: create a PRJ, export and import the x70
// configuration workbook. Also the shared FDT frame session and the reflection
// helpers the other verbs use.
using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Reflection;
using System.Runtime.CompilerServices;
using FdtDtm.Sample.ProjectFileAdapter;
using FdtDtm.Sample.ProjectService;
using FdtDtm.Sample.ProjectService.Interface;
using Fdt.Dtm.Functions;
using OEMFDTContainer.Runtime;
using TSF.CBS.FdtDtm.FdtContainerService;
using TSF.ToolPattern.Hosting;

internal static class Dtm
{
    public const string X70 = "SCADAPack x70";
    public const string CommDtm = "SCADAPack CommDTM";

    public static PropertyInfo FindProperty(Type type, string name)
    {
        while (type != null)
        {
            PropertyInfo property = type.GetProperty(
                name, BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic);
            if (property != null) return property;
            type = type.BaseType;
        }
        throw new MissingMemberException(name);
    }

    public static object Construct(Type type, params object[] arguments)
    {
        return Activator.CreateInstance(
            type, BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic,
            null, arguments, CultureInfo.InvariantCulture);
    }

    public static object DeviceModel(IFDT2DTMProxy proxy)
    {
        object providerInteractor = proxy.FDTDTM.CommandFunction;
        object signalAdapter = FindProperty(providerInteractor.GetType(), "WrappedObject")
            .GetValue(providerInteractor, null);
        object roleContainer = FindProperty(signalAdapter.GetType(), "DeviceRoleContainer")
            .GetValue(signalAdapter, null);
        object roleAccess = FindProperty(roleContainer.GetType(), "DeviceModelRoleAccess")
            .GetValue(roleContainer, null);
        object provider = FindProperty(roleAccess.GetType(), "CommandFunction")
            .GetValue(roleAccess, null);
        return FindProperty(provider.GetType(), "DeviceModel").GetValue(provider, null);
    }

    public static object ParameterAccess(object deviceModel)
    {
        object offlineDataset = FindProperty(deviceModel.GetType(), "OfflineDataset").GetValue(deviceModel, null);
        return FindProperty(offlineDataset.GetType(), "ParameterAccess").GetValue(offlineDataset, null);
    }

    public static bool Is(IDTMListItem item, string typeName)
    {
        return String.Equals(item.DTMTypeInfo.Name, typeName, StringComparison.OrdinalIgnoreCase);
    }

    public static object Flag(object value)
    {
        return value is bool ? value : Convert.ToString(value, CultureInfo.InvariantCulture);
    }

    // Runs the WPF dispatcher until done() or the timeout. Vendor callbacks need it.
    public static bool Pump(Func<bool> done, int timeoutMs)
    {
        System.Diagnostics.Stopwatch watch = System.Diagnostics.Stopwatch.StartNew();
        while (!done())
        {
            if (watch.ElapsedMilliseconds >= timeoutMs) return false;
            DoEvents();
            System.Threading.Thread.Sleep(20);
        }
        return true;
    }

    // A synchronous Invoke does not drain the dispatcher or the WinForms message queue; the DNP3
    // file transfer needs both pumped or a large write times out with "Connection Lost".
    private static void DoEvents()
    {
        var frame = new System.Windows.Threading.DispatcherFrame();
        System.Windows.Threading.Dispatcher.CurrentDispatcher.BeginInvoke(System.Windows.Threading.DispatcherPriority.Background,
            new System.Windows.Threading.DispatcherOperationCallback(delegate(object f) { ((System.Windows.Threading.DispatcherFrame)f).Continue = false; return null; }), frame);
        System.Windows.Threading.Dispatcher.PushFrame(frame);
        System.Windows.Forms.Application.DoEvents();
    }
}

internal enum Completion
{
    SaveAndReopen,
    Discard,
}

internal sealed class FrameContext
{
    public IFrameProject Project;
    public IDTMCatalog Catalog;
    public string ProjectPath;
    public Dictionary<string, object> Result;

    public List<IDTMListItem> Items(string typeName)
    {
        List<IDTMListItem> items = new List<IDTMListItem>();
        foreach (IDTMListItem item in Project.DTMs)
            if (Dtm.Is(item, typeName)) items.Add(item);
        return items;
    }

    public IDTMListItem SingleX70()
    {
        List<IDTMListItem> items = Items(Dtm.X70);
        if (items.Count != 1)
            throw new BridgeException("unsupported_project",
                "Configuration operations require exactly one SCADAPack x70 DTM; found " + items.Count, null, 1);
        return items[0];
    }
}

// One FDT container session on one project: open (or create), run a body,
// then either save, close and reopen to verify, or discard all changes.
internal static class Frame
{
    [MethodImpl(MethodImplOptions.NoInlining)]
    public static void Run(string projectPath, string createController, Dictionary<string, object> result,
        Func<FrameContext, Completion> body)
    {
        bool creating = createController != null;
        string projectName = Path.GetFileNameWithoutExtension(projectPath);
        HeadlessEnvironment hostEnvironment = new HeadlessEnvironment(Program.Install);

        FileAdapter2 fileAdapter = new FileAdapter2(new HeadlessProjectSelector());
        typeof(FileAdapter2).GetProperty("Environment").SetValue(fileAdapter, hostEnvironment, null);
        fileAdapter.Initialize();
        if (!creating) fileAdapter.PrepareProjectItem(projectName, projectPath);

        LogEventListener log = new LogEventListener();
        TSF.CBS.FdtDtm.FdtContainerService.CatalogDBAdapter.CatalogDBAdapter catalog =
            new TSF.CBS.FdtDtm.FdtContainerService.CatalogDBAdapter.CatalogDBAdapter(hostEnvironment);
        string catalogPath = Path.Combine(hostEnvironment.CommonApplicationDataPath, "DTMCatalog", "DTMCatalog.xml");
        if (!catalog.SetCatalogFullPath(catalogPath))
            throw new InvalidOperationException("Could not select DTM catalog: " + catalogPath);

        ExternalDependency external = new ExternalDependency();
        string installedConfig = Path.Combine(Program.Install, @"CBS\FDTDTM\RuntimeFrame.dll.config");
        // Keep generated runtime settings beside the private helper, never inside
        // the installed Schneider framework directory. FdtContainerService joins
        // its entry-assembly directory and this argument as strings, so it must be
        // a relative file name.
        string runtimeConfig = "schneider-plc-rtu-mcp.RuntimeFrame.config";
        string privateConfig = Path.Combine(AppDomain.CurrentDomain.BaseDirectory, runtimeConfig);
        string configText = File.ReadAllText(installedConfig).Replace(
            @".\CBS\FDTDTM\FDT XML Schemas",
            Path.Combine(Program.Install, @"CBS\FDTDTM\FDT XML Schemas"));
        File.WriteAllText(privateConfig, configText);
        using (FdtContainerService container = new FdtContainerService(catalog, log, runtimeConfig, external))
        {
            typeof(FdtContainerService).GetMethod(
                "Initialize", BindingFlags.Instance | BindingFlags.NonPublic).Invoke(container, null);
            CompositeDtmEnvironment projectEnvironment = new CompositeDtmEnvironment(fileAdapter, container);
            IDTMCatalog dtmCatalog = container.FdtContainer.GetDTMCatalog(DataAccessModeEnum.read, log);
            result["catalog_device_types"] = dtmCatalog.DeviceTypeQuery("", "").Length;
            UserInformation[] competing;
            IFrameProject project;
            if (creating)
            {
                project = container.FdtContainer.CreateProject(projectName, projectEnvironment, log);
                Populate(project, dtmCatalog, createController);
                result["created"] = projectPath;
                result["controller"] = createController;
            }
            else
            {
                project = container.FdtContainer.OpenProject(
                    projectName, projectEnvironment, DataAccessModeEnum.exclusive, out competing, log);
                result["opened"] = projectPath;
            }
            result["dtm_count"] = project.DTMs.Count();
            List<object> dtms = new List<object>();
            foreach (IDTMListItem item in project.DTMs)
            {
                Fdt2TypeInfoProvider fdt2 = item.DTMTypeInfo as Fdt2TypeInfoProvider;
                dtms.Add(Protocol.Map("id", item.DTMID, "tag", item.TAG, "type", item.DTMTypeInfo.Name,
                    "installed", item.IsInstalled, "root", fdt2 == null ? null : fdt2.DtmRootPath));
            }
            result["dtms"] = dtms;

            FrameContext context = new FrameContext();
            context.Project = project;
            context.Catalog = dtmCatalog;
            context.ProjectPath = projectPath;
            context.Result = result;
            Completion completion = body(context);
            DialogPolicy.ThrowIfAborted();
            if (completion == Completion.Discard)
            {
                project.DisposeRequest(false);
                fileAdapter.Close(projectName);
                dtmCatalog.Dispose();
                result["saved"] = false;
                return;
            }
            project.SaveProject(true);
            fileAdapter.Save(projectName, projectPath, creating);
            project.DisposeRequest(false);
            fileAdapter.Close(projectName);
            result["saved"] = true;

            fileAdapter.PrepareProjectItem(projectName, projectPath);
            CompositeDtmEnvironment verifyEnvironment = new CompositeDtmEnvironment(fileAdapter, container);
            IFrameProject verified = container.FdtContainer.OpenProject(
                projectName, verifyEnvironment, DataAccessModeEnum.exclusive, out competing, log);
            result["reopened_dtm_count"] = verified.DTMs.Count();
            verified.DisposeRequest(false);
            dtmCatalog.Dispose();
        }
        fileAdapter.Close(projectName);
        DialogPolicy.ThrowIfAborted();
    }

    private static void Populate(IFrameProject project, IDTMCatalog dtmCatalog, string controller)
    {
        DTMCatalogData.DeviceTypeInfoEntry commEntry = null;
        DTMCatalogData.DeviceTypeInfoEntry controllerEntry = null;
        foreach (DTMCatalogData.DeviceTypeInfoEntry entry in dtmCatalog.DeviceTypeQuery("", ""))
        {
            if (entry.Name == Dtm.CommDtm) commEntry = entry;
            if (entry.Name == controller) controllerEntry = entry;
        }
        if (commEntry == null || controllerEntry == null)
            throw new BridgeException("catalog", "The installed catalog does not contain the SCADAPack CommDTM and " + controller + " DTM.", null, 1);
        IDTMListItem commItem = project.DTMs.AddDtm(TypeInfoProvider.Create(commEntry));
        project.Topology.AddDTM(commItem.DTMID, "", "", false);
        string channelId = null;
        using (IDTMProxy commProxy = commItem.OpenDTM())
        {
            foreach (CommChannelInfo channel in commProxy.CommChannelInfos)
            {
                Protocol.Event("comm_channel", "id", channel.Id, "label", channel.Label);
                if (channelId == null) channelId = channel.Id;
            }
        }
        if (channelId == null)
            throw new BridgeException("catalog", "The SCADAPack CommDTM exposed no communication channel.", null, 1);
        IDTMListItem controllerItem = project.DTMs.AddDtm(TypeInfoProvider.Create(controllerEntry));
        project.Topology.AddDTM(controllerItem.DTMID, commItem.DTMID, channelId, true);
        using (IDTMProxy controllerProxy = controllerItem.OpenDTM())
        {
            controllerProxy.Save();
        }
    }
}

internal static class ConfigTransfer
{
    [MethodImpl(MethodImplOptions.NoInlining)]
    public static Dictionary<string, object> Create(Request request)
    {
        string projectPath = request.FullPath("project");
        if (File.Exists(projectPath))
            throw new BridgeException("exists", "args.project already exists: " + projectPath, null, 2);
        string controller = request.OptionalArg("controller") ?? Dtm.X70;
        if (controller != Dtm.X70)
            throw Request.Bad("args.controller must be '" + Dtm.X70 + "'");
        Dictionary<string, object> result = new Dictionary<string, object>();
        Frame.Run(projectPath, controller, result, delegate(FrameContext context) { return Completion.SaveAndReopen; });
        return result;
    }

    [MethodImpl(MethodImplOptions.NoInlining)]
    public static Dictionary<string, object> Export(Request request)
    {
        string projectPath = request.ExistingFile("project");
        string output = request.FullPath("output");
        Dictionary<string, object> result = new Dictionary<string, object>();
        int settleMs = request.Int("settle_ms", 3000, 0, 120000);
        int attempts = request.Int("max_attempts", 5, 2, 20);
        Frame.Run(projectPath, null, result, delegate(FrameContext context)
        {
            using (IDTMProxy proxy = context.SingleX70().OpenDTM())
                ExportStable((IFDT2DTMProxy)proxy, output, result, settleMs, attempts);
            // An export never changes the project, so nothing is saved or reopened.
            return Completion.Discard;
        });
        return result;
    }

    [MethodImpl(MethodImplOptions.NoInlining)]
    public static Dictionary<string, object> Import(Request request)
    {
        string projectPath = request.ExistingFile("project");
        string workbook = request.ExistingFile("workbook");
        Dictionary<string, object> result = new Dictionary<string, object>();
        Frame.Run(projectPath, null, result, delegate(FrameContext context)
        {
            using (IDTMProxy proxy = context.SingleX70().OpenDTM())
            {
                if (ImportWorkbook((IFDT2DTMProxy)proxy, workbook, result)) return Completion.SaveAndReopen;
            }
            Program.ExitCode = 3;  // rejected: reported as a result, nothing saved
            return Completion.Discard;
        });
        return result;
    }

    private static object CreateExcelConfig(object deviceModel, out Type excelType)
    {
        Assembly dtmAssembly = deviceModel.GetType().Assembly;
        excelType = dtmAssembly.GetType("Schneider_Electric.SCADAPackRTUDeviceDtm.Dtm.ThirdParty.ExcelConfigFile", true);
        return Dtm.Construct(excelType, deviceModel, CultureInfo.GetCultureInfo("en-US"));
    }

    // The DTM can report itself open before its dataset has finished loading, and
    // an export taken then is silently truncated. Let the dispatcher run for a
    // settling period, then export repeatedly until two consecutive exports have
    // the same length. A configuration that never stabilises is an error, never a
    // partial result.
    private static void ExportStable(IFDT2DTMProxy proxy, string outputPath, Dictionary<string, object> result,
        int settleMs, int maxAttempts)
    {
        Protocol.Event("export_settling", "settle_ms", settleMs);
        Dtm.Pump(delegate { return false; }, settleMs);
        List<object> attempts = new List<object>();
        long previous = -1;
        bool stable = false;
        for (int attempt = 1; attempt <= maxAttempts; attempt++)
        {
            Dictionary<string, object> attemptResult = new Dictionary<string, object>();
            ExportWorkbook(proxy, outputPath, attemptResult);
            long length = (long)attemptResult["bytes"];
            attempts.Add(Protocol.Map("attempt", attempt, "bytes", length));
            Protocol.Event("export_attempt", "attempt", attempt, "bytes", length);
            result["export_canceled"] = attemptResult["export_canceled"];
            result["export_complex_objects"] = attemptResult["export_complex_objects"];
            result["exported"] = attemptResult["exported"];
            result["bytes"] = length;
            if (length == previous)
            {
                stable = true;
                break;
            }
            previous = length;
            Dtm.Pump(delegate { return false; }, 2000);
        }
        result["export_attempts"] = attempts;
        result["export_stable"] = stable;
        if (!stable)
            throw new BridgeException("export_unstable",
                "The configuration export did not stabilise after " + maxAttempts
                + " attempts; the DTM dataset may still be loading.",
                Protocol.Map("attempts", attempts), 1);
    }

    private static void ExportWorkbook(IFDT2DTMProxy proxy, string outputPath, Dictionary<string, object> result)
    {
        object deviceModel = Dtm.DeviceModel(proxy);
        Assembly dtmAssembly = deviceModel.GetType().Assembly;
        Type excelType;
        object excel = CreateExcelConfig(deviceModel, out excelType);
        Type configType = dtmAssembly.GetType("Schneider_Electric.SCADAPackRTUDeviceDtm.Dtm.ConfigFile.ConfigParameters", true);
        object config = Dtm.Construct(configType, Dtm.ParameterAccess(deviceModel), deviceModel);
        Directory.CreateDirectory(Path.GetDirectoryName(outputPath));
        using (FileStream stream = new FileStream(outputPath, FileMode.Create, FileAccess.Write, FileShare.None))
        {
            object[] invokeArguments = { stream, config, null, "Exporting configuration...", false, false };
            excelType.GetMethod("CreateFromParameterSet", BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic)
                .Invoke(excel, invokeArguments);
            result["export_canceled"] = Dtm.Flag(invokeArguments[4]);
            result["export_complex_objects"] = Dtm.Flag(invokeArguments[5]);
        }
        result["exported"] = outputPath;
        result["bytes"] = new FileInfo(outputPath).Length;
    }

    private static bool ImportWorkbook(IFDT2DTMProxy proxy, string inputPath, Dictionary<string, object> result)
    {
        object deviceModel = Dtm.DeviceModel(proxy);
        Type excelType;
        object excel = CreateExcelConfig(deviceModel, out excelType);
        string logPath = Path.ChangeExtension(inputPath, ".import.log.txt");
        bool imported;
        object[] invokeArguments;
        using (FileStream input = new FileStream(inputPath, FileMode.Open, FileAccess.Read, FileShare.Read))
        using (FileStream log = new FileStream(logPath, FileMode.Create, FileAccess.Write, FileShare.Read))
        {
            invokeArguments = new object[] { input, log, null, "Importing configuration...", false };
            imported = (bool)excelType.GetMethod("Parse", BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic)
                .Invoke(excel, invokeArguments);
        }
        bool canceled = invokeArguments[4] is bool && (bool)invokeArguments[4];
        result["imported"] = imported;
        result["canceled"] = Dtm.Flag(invokeArguments[4]);
        result["workbook"] = inputPath;
        result["log"] = logPath;
        result["log_bytes"] = new FileInfo(logPath).Length;
        if (!imported || canceled)
        {
            Protocol.Event("log", "message", "The x70 DTM rejected or cancelled the workbook. See " + logPath);
            return false;
        }
        proxy.Save();
        return true;
    }
}
