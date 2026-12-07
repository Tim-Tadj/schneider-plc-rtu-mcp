// Online verbs: connect to the RTU and probe it, or read, write or download.
// PHYSICAL / ONLINE_READ: the host only runs these from a committed ticket.
//
// args: project, mode (probe|read|write|download),
//       address {protocol: TCP, host, port, dnp3_address} (optional),
//       active_protocol {id, name} (optional), logic_app_password (secret, optional),
//       skip_firmware_check, stay_connected (booleans, optional)
using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Reflection;
using System.Runtime.CompilerServices;
using FdtDtm.Sample.ProjectService;
using FdtDtm.Sample.ProjectService.Interface;
using Fdt.Dtm.Functions;
using OEMFDTContainer.Runtime;
using TSF.CBS.FdtDtm.FdtContainerService;

internal sealed class OnlineOptions
{
    public string ProjectPath;
    public string Mode;
    public Dictionary<string, object> Address;
    public Dictionary<string, object> ActiveProtocol;
    public string LogicAppPassword;  // never echoed
    public bool SkipFirmwareCheck;
    public bool StayConnected;
}

internal sealed class DownloadState
{
    public volatile bool Finished;
    public volatile bool Success;
}

internal static class Online
{
    private static readonly string[] Modes = { "probe", "read", "write", "download" };
    private static readonly string[] Protocols = { "TCP", "USB", "UDP", "SerialLine" };

    [MethodImpl(MethodImplOptions.NoInlining)]
    public static Dictionary<string, object> Run(Request request)
    {
        OnlineOptions options = new OnlineOptions();
        options.ProjectPath = request.ExistingFile("project");
        options.Mode = request.Required("mode");
        if (Array.IndexOf(Modes, options.Mode) < 0)
            throw Request.Bad("args.mode must be one of " + String.Join(", ", Modes));
        options.Address = request.Object("address");
        options.ActiveProtocol = request.Object("active_protocol");
        options.LogicAppPassword = request.OptionalArg("logic_app_password") ?? "";
        options.SkipFirmwareCheck = request.Bool("skip_firmware_check", false);
        options.StayConnected = request.Bool("stay_connected", false);
        if (options.Address != null) ValidateAddress(options.Address);

        Dictionary<string, object> result = new Dictionary<string, object>();
        result["mode"] = options.Mode;
        Frame.Run(options.ProjectPath, null, result, delegate(FrameContext context)
        {
            bool ok;
            using (IDTMProxy proxy = context.SingleX70().OpenDTM())
                ok = Operate((IFDT2DTMProxy)proxy, options, result);
            result["ok"] = ok;
            if (!ok) Program.ExitCode = 4;
            // Online operations never save the project, except a successful read,
            // which uploads the device configuration into this scratch copy.
            return ok && options.Mode == "read" ? Completion.SaveAndReopen : Completion.Discard;
        });
        return result;
    }

    private static void ValidateAddress(Dictionary<string, object> address)
    {
        string protocol = Request.OptionalString(address, "protocol") ?? "TCP";
        if (protocol != "TCP") throw Request.Bad("args.address.protocol must be TCP");
        if (String.IsNullOrEmpty(Request.OptionalString(address, "host"))) throw Request.Bad("args.address.host is required");
        Number(address, "port", 1, 65535);
        Number(address, "dnp3_address", 0, 65519);
    }

    private static ushort Number(Dictionary<string, object> map, string key, int minimum, int maximum)
    {
        object value;
        if (!map.TryGetValue(key, out value) || !(value is int)) throw Request.Bad("args.address." + key + " must be an integer");
        int number = (int)value;
        if (number < minimum || number > maximum)
            throw Request.Bad("args.address." + key + " must be between " + minimum + " and " + maximum);
        return (ushort)number;
    }

    private static Guid ProtocolId(string protocol)
    {
        string typeName = protocol == "SerialLine" ? "SerialLine" : protocol.Substring(0, 1) + protocol.Substring(1).ToLowerInvariant();
        Type constants = Type.GetType("Fdt.Dnp3.Dnp3" + typeName + "Constants, FDT.Datatypes.DNP3." + protocol +
            ", Version=0.5.0.0, Culture=neutral, PublicKeyToken=6b6a86d52a965bde", false);
        if (constants == null) return Guid.Empty;
        return (Guid)constants.GetProperty("ProtocolId").GetValue(Activator.CreateInstance(constants), null);
    }

    private static List<object> Addresses(Fdt.Dtm.Network.AddressInfo info)
    {
        List<object> list = new List<object>();
        if (info != null && info.DeviceAddresses != null)
            foreach (Fdt.Dtm.Network.DeviceAddress a in info.DeviceAddresses)
                list.Add(Protocol.Map("id", a.Id, "address", (a.Address ?? "").Replace('\r', ' ').Replace('\n', ' ')));
        return list;
    }

    // Reads (and, when requested, sets) the DNP3 device addresses and active protocols.
    public static void Addressing(IFDT2DTMProxy proxy, OnlineOptions options, Dictionary<string, object> result)
    {
        Dictionary<string, object> addresses = new Dictionary<string, object>();
        foreach (string protocol in Protocols)
        {
            Guid protocolId = ProtocolId(protocol);
            if (protocolId == Guid.Empty) { addresses[protocol] = "protocol_missing"; continue; }
            try
            {
                addresses[protocol] = Addresses(proxy.GetAddressInfo(protocolId));
                if (protocol == "TCP" && options.Address != null) SetTcpAddress(proxy, protocolId, options.Address, result);
            }
            catch (Exception exc)
            {
                while (exc.InnerException != null) exc = exc.InnerException;
                addresses[protocol] = "error: " + exc.GetType().Name + ": " + exc.Message;
            }
        }
        result["addresses"] = addresses;
        try
        {
            Fdt.Dtm.Network.INetworkData networkData = proxy.FDTDTM.NetworkData;
            result["active_protocols"] = ActiveProtocols(networkData);
            if (options.ActiveProtocol != null)
            {
                string id = Request.OptionalString(options.ActiveProtocol, "id");
                string name = Request.OptionalString(options.ActiveProtocol, "name");
                if (String.IsNullOrEmpty(id) || String.IsNullOrEmpty(name))
                    throw Request.Bad("args.active_protocol needs id and name");
                Fdt.FdtList<Fdt.BusCategory> list = new Fdt.FdtList<Fdt.BusCategory>();
                list.Add(new Fdt.BusCategory(new Guid(id), name, Fdt.BusCategory.CategoryType.Required));
                networkData.ActiveProtocols = list;
                result["active_protocols_after"] = ActiveProtocols(networkData);
            }
        }
        catch (BridgeException)
        {
            throw;
        }
        catch (Exception exc)
        {
            while (exc.InnerException != null) exc = exc.InnerException;
            result["active_protocol_error"] = exc.GetType().Name + ": " + exc.Message;
        }
    }

    private static List<object> ActiveProtocols(Fdt.Dtm.Network.INetworkData networkData)
    {
        List<object> list = new List<object>();
        foreach (Fdt.BusCategory c in networkData.ActiveProtocols)
            list.Add(Protocol.Map("id", c.ProtocolId.ToString(), "name", c.ProtocolName, "type", c.CommunicationType.ToString()));
        return list;
    }

    private static void SetTcpAddress(IFDT2DTMProxy proxy, Guid protocolId, Dictionary<string, object> address,
        Dictionary<string, object> result)
    {
        Type ipType = Type.GetType("Fdt.Dtm.Network.Dnp3.Dnp3DeviceIPAddress, FDT.Datatypes.DNP3, Version=0.5.0.0, Culture=neutral, PublicKeyToken=6b6a86d52a965bde", true);
        object next = Activator.CreateInstance(ipType);
        ipType.GetProperty("IPAddressOrHostName").SetValue(next, Request.OptionalString(address, "host"), null);
        ipType.GetProperty("Port").SetValue(next, Number(address, "port", 1, 65535), null);
        ipType.GetProperty("TargetAddress").SetValue(next, Number(address, "dnp3_address", 0, 65519), null);
        PropertyInfo modeProperty = ipType.GetProperty("AddressingModeSelection");
        modeProperty.SetValue(next, Enum.Parse(modeProperty.PropertyType, "Dnp3Ip"), null);
        Type wrapperType = typeof(Fdt.Dtm.Network.DeviceAddress<>).MakeGenericType(ipType);
        object wrapped = Activator.CreateInstance(wrapperType, new object[] { 1, next });
        proxy.SetDeviceAddress(protocolId, (Fdt.Dtm.Network.DeviceAddress)wrapped);
        // The frame-side set does not reach the DTM; write the DTM's own network data as well.
        Fdt.Dtm.Network.AddressInfo dtmInfo = new Fdt.Dtm.Network.AddressInfo(protocolId);
        dtmInfo.DeviceAddresses = new Fdt.FdtList<Fdt.Dtm.Network.DeviceAddress>();
        dtmInfo.DeviceAddresses.Add((Fdt.Dtm.Network.DeviceAddress)wrapped);
        proxy.FDTDTM.NetworkData.SetAddressInfo(dtmInfo);
        result["address_after"] = Addresses(proxy.FDTDTM.NetworkData.GetAddressInfo(protocolId));
    }

    private static bool Operate(IFDT2DTMProxy proxy, OnlineOptions options, Dictionary<string, object> result)
    {
        DownloadState download = new DownloadState();
        proxy.Events.DTMDownloadFinished += delegate(object s, string id, bool ok)
        {
            download.Success = ok;
            download.Finished = true;
            Protocol.Event("download_finished", "ok", ok, "invoke_id", id);
        };
        proxy.Events.DTMError += delegate(object s, string a, string b)
        {
            Protocol.Event("dtm_error", "message", (a ?? "") + " | " + (b ?? ""));
        };
        Addressing(proxy, options, result);
        DialogPolicy.ThrowIfAborted();
        result["online_transfer"] = proxy.SupportedOnlineTransfer.ToString();
        // The write opens its own DNP3 connection; going online first makes the CommDTM
        // reject it as a duplicate target address (msgDeviceAddressInUse), so writes and
        // reads go online OnDemand unless stay_connected is requested.
        bool onDemand = (options.Mode == "write" || options.Mode == "read") && !options.StayConnected;
        proxy.GoOnline(onDemand ? Fdt.Dtm.ConnectMode.OnDemand : Fdt.Dtm.ConnectMode.StayConnected);
        Dtm.Pump(delegate { return proxy.IsOnline; }, 60000);
        Protocol.Event("online", "is_online", proxy.IsOnline, "state", proxy.DTMState.ToString());
        if (!proxy.IsOnline) { result["error"] = "not_online"; return false; }
        try
        {
            result["device_after_online"] = Diagnose.DeviceInfo(proxy);
            DialogPolicy.ThrowIfAborted();
            if (options.Mode == "probe")
            {
                Dtm.Pump(delegate { return false; }, 15000);
                result["device_after_15s"] = Diagnose.DeviceInfo(proxy);
                result["functions"] = Diagnose.Functions(proxy.DTMFunctions.FunctionItems);
                return true;
            }
            if (options.Mode == "write") return Write(proxy, options, result);
            if (options.Mode == "read") return Read(proxy, options, result);
            return Download(proxy, result, download);
        }
        finally
        {
            if (proxy.IsOnline)
            {
                proxy.GoOffline(false);
                Dtm.Pump(delegate { return !proxy.IsOnline; }, 30000);
                result["went_offline"] = !proxy.IsOnline;
            }
        }
    }

    private static void WaitForDeviceInfo(IFDT2DTMProxy proxy, Dictionary<string, object> result)
    {
        object model = Dtm.DeviceModel(proxy);
        PropertyInfo firmware = Dtm.FindProperty(model.GetType(), "DeviceCurrentFirmwareVersion");
        Dtm.Pump(delegate { object v = firmware.GetValue(model, null); return v != null && v.ToString().Length > 0; }, 90000);
        result["device_before_transfer"] = Diagnose.DeviceInfo(proxy);
    }

    private static bool Write(IFDT2DTMProxy proxy, OnlineOptions options, Dictionary<string, object> result)
    {
        // Same call RemoteConnect's Online page uses for "Write"
        // (OnlineUiMessageHandler.WriteConfigurationFromDevice): the x70 DTM builds the
        // TRSS manifest (configuration + logic application) and transfers it.
        WaitForDeviceInfo(proxy, result);
        StartLogicEditor(proxy, options, result);
        DialogPolicy.ThrowIfAborted();
        Fdt.Dtm.IOnlineOperation operations = proxy.FDTDTM.OnlineOperations;
        result["write_supported_transfers"] = operations.SupportedTransfers.ToString();
        int lastPercent = -1;
        Fdt.ProgressCallback progress = delegate(Fdt.ProgressInfo info, object state)
        {
            if (info == null) return;
            if (info.PercentComplete != lastPercent || !String.IsNullOrEmpty(info.Message))
                Protocol.Event("progress", "phase", "write", "percent", info.PercentComplete, "message", info.Message ?? "");
            lastPercent = info.PercentComplete;
        };
        Protocol.Event("transfer_started", "mode", "write");
        IAsyncResult pending = operations.BeginWriteDataToDevice(progress, null, null);
        Dtm.Pump(delegate { return pending.IsCompleted; }, 1800000);
        if (!pending.IsCompleted)
        {
            result["write_result"] = "timeout";
            operations.CancelWriteDataToDevice(pending);
            return false;
        }
        try
        {
            operations.EndWriteDataToDevice(pending);
        }
        catch (Exception exc)
        {
            while (exc is TargetInvocationException && exc.InnerException != null) exc = exc.InnerException;
            result["write_result"] = "failed";
            result["write_error"] = exc.GetType().Name + ": " + exc.Message;
            return false;
        }
        result["write_result"] = "ok";
        return true;
    }

    private static bool Read(IFDT2DTMProxy proxy, OnlineOptions options, Dictionary<string, object> result)
    {
        WaitForDeviceInfo(proxy, result);
        if (options.SkipFirmwareCheck)
        {
            object model = Dtm.DeviceModel(proxy);
            PropertyInfo check = Dtm.FindProperty(model.GetType(), "PerformFirmwareVersionCheck");
            result["firmware_check_before"] = Convert.ToString(check.GetValue(model, null), CultureInfo.InvariantCulture);
            MethodInfo setter = check.GetSetMethod(true);
            if (setter != null) setter.Invoke(model, new object[] { false });
            result["firmware_check_after"] = Convert.ToString(check.GetValue(model, null), CultureInfo.InvariantCulture);
        }
        StartLogicEditor(proxy, options, result);
        DialogPolicy.ThrowIfAborted();
        Fdt.Dtm.IOnlineOperation operations = proxy.FDTDTM.OnlineOperations;
        Fdt.ProgressCallback progress = delegate(Fdt.ProgressInfo info, object state)
        {
            if (info != null && !String.IsNullOrEmpty(info.Message))
                Protocol.Event("progress", "phase", "read", "percent", info.PercentComplete, "message", info.Message);
        };
        IAsyncResult reading = operations.BeginReadDataFromDevice(progress, null, null);
        Dtm.Pump(delegate { return reading.IsCompleted; }, 1800000);
        if (!reading.IsCompleted)
        {
            result["read_result"] = "timeout";
            operations.CancelReadDataFromDevice(reading);
            return false;
        }
        try
        {
            operations.EndReadDataFromDevice(reading);
        }
        catch (Exception exc)
        {
            while (exc is TargetInvocationException && exc.InnerException != null) exc = exc.InnerException;
            result["read_result"] = "failed";
            result["read_error"] = exc.GetType().Name + ": " + exc.Message;
            return false;
        }
        result["read_result"] = "ok";
        return true;
    }

    private static bool Download(IFDT2DTMProxy proxy, Dictionary<string, object> result, DownloadState download)
    {
        if (proxy.SupportedOnlineTransfer != Fdt.Dtm.SupportedTransfer.OnlyDownload &&
            proxy.SupportedOnlineTransfer != Fdt.Dtm.SupportedTransfer.BothUploadAndDownload)
            throw new BridgeException("unsupported", "DTM does not support download: " + proxy.SupportedOnlineTransfer, null, 4);
        DialogPolicy.ThrowIfAborted();
        Protocol.Event("transfer_started", "mode", "download");
        proxy.DownloadParameters();
        Dtm.Pump(delegate { return download.Finished; }, 900000);
        result["download_result"] = download.Finished ? (download.Success ? "ok" : "failed") : "timeout";
        return download.Finished && download.Success;
    }

    // RemoteConnect's GUI starts the Logic Editor (Control Expert engine) in the
    // background when the project opens; the TRSS write waits for it.
    private static void StartLogicEditor(IFDT2DTMProxy proxy, OnlineOptions options, Dictionary<string, object> result)
    {
        object model = Dtm.DeviceModel(proxy);
        MethodInfo start = model.GetType().GetMethod("StartUnityProInBackground", BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic);
        if (start == null) { result["logic_start"] = "missing"; return; }
        string prj = options.ProjectPath;
        // Same as DtmMessageConnector.HandleSetParametersRequest("UnityProProjectPath").
        Type mediatorType = model.GetType().Assembly.GetType("Schneider_Electric.SCADAPackRTUDeviceDtm.Dtm.UnityPro.UnityProMediator", true);
        MethodInfo instance = mediatorType.GetMethod("Instance", BindingFlags.Static | BindingFlags.Public | BindingFlags.NonPublic);
        object mediator = instance.Invoke(null, new object[instance.GetParameters().Length]);
        if (mediator == null) { result["logic_start"] = "no_mediator"; return; }
        Dtm.FindProperty(mediatorType, "UnityProProjectFolder").SetValue(mediator, Path.GetDirectoryName(prj), null);
        Dtm.FindProperty(mediatorType, "UnityProProjectName").SetValue(mediator, Path.GetFileNameWithoutExtension(prj), null);
        // (rtuType, libsetVersion, appPassword): empty rtuType -> project device type; empty libset -> keep the project's.
        object[] arguments = { "", "", options.LogicAppPassword };
        if (start.GetParameters().Length != arguments.Length) { result["logic_start"] = "unexpected_signature"; return; }
        start.Invoke(model, arguments);
        result["logic_start"] = "requested";
        object running = null;
        Dtm.Pump(delegate
        {
            running = Dtm.FindProperty(mediatorType, "IsApplicationRunning").GetValue(mediator, null);
            return running is bool && (bool)running;
        }, 300000);
        result["logic_running"] = running is bool && (bool)running;
    }
}
