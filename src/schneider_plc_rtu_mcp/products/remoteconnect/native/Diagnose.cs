// Diagnose verb: offline reflection dumps for development. Never goes online
// and never saves the project.
//
// args: project, what (functions|parameters|validate), target (comm|x70, for parameters)
using System;
using System.Collections;
using System.Collections.Generic;
using System.Globalization;
using System.Reflection;
using System.Runtime.CompilerServices;
using FdtDtm.Sample.ProjectService;
using FdtDtm.Sample.ProjectService.Interface;
using Fdt.Dtm.Functions;
using OEMFDTContainer.Runtime;
using TSF.CBS.FdtDtm.FdtContainerService;

internal static class Diagnose
{
    private static readonly string[] Kinds = { "functions", "parameters", "validate" };

    [MethodImpl(MethodImplOptions.NoInlining)]
    public static Dictionary<string, object> Run(Request request)
    {
        string projectPath = request.ExistingFile("project");
        string what = request.Required("what");
        if (Array.IndexOf(Kinds, what) < 0) throw Request.Bad("args.what must be one of " + String.Join(", ", Kinds));
        string target = request.OptionalArg("target") ?? "x70";
        if (target != "comm" && target != "x70") throw Request.Bad("args.target must be comm or x70");
        Dictionary<string, object> result = new Dictionary<string, object>();
        result["what"] = what;
        Frame.Run(projectPath, null, result, delegate(FrameContext context)
        {
            if (what == "functions")
            {
                using (IDTMProxy proxy = context.SingleX70().OpenDTM())
                    result["functions"] = Functions(proxy.DTMFunctions.FunctionItems);
            }
            else if (what == "parameters")
            {
                List<IDTMListItem> items = context.Items(target == "x70" ? Dtm.X70 : Dtm.CommDtm);
                if (items.Count != 1)
                    throw new BridgeException("unsupported_project", "Expected exactly one " + target + " DTM; found " + items.Count, null, 1);
                using (IDTMProxy proxy = items[0].OpenDTM())
                {
                    Comm.WaitUntilRunning((IFDT2DTMProxy)proxy);
                    List<object> channels = new List<object>();
                    foreach (CommChannelInfo channel in proxy.CommChannelInfos)
                        channels.Add(Protocol.Map("id", channel.Id, "label", channel.Label));
                    result["channels"] = channels;
                    result["parameters"] = Parameters((IFDT2DTMProxy)proxy);
                }
            }
            else
            {
                using (IDTMProxy proxy = context.SingleX70().OpenDTM())
                {
                    OnlineOptions options = new OnlineOptions();
                    options.ProjectPath = projectPath;
                    Online.Addressing((IFDT2DTMProxy)proxy, options, result);
                    result["validation"] = Validate((IFDT2DTMProxy)proxy);
                }
            }
            return Completion.Discard;
        });
        return result;
    }

    public static List<object> Functions(IEnumerable<FunctionItem> items)
    {
        List<object> list = new List<object>();
        Collect(items, "", list);
        return list;
    }

    private static void Collect(IEnumerable<FunctionItem> items, string prefix, List<object> list)
    {
        foreach (FunctionItem function in items)
        {
            FunctionGroup group = function as FunctionGroup;
            if (group != null)
            {
                Collect(group.FunctionItems, prefix + group.Label + "/", list);
                continue;
            }
            ExecutableFunction executable = function as ExecutableFunction;
            if (executable == null) continue;
            List<object> arguments = new List<object>();
            CommandFunction command = function as CommandFunction;
            if (command != null && command.InputArguments != null)
                foreach (FunctionArgumentDescription argument in command.InputArguments)
                    arguments.Add(Protocol.Map("id", argument.Id, "label", argument.Label, "type", Convert.ToString(argument.DataType),
                        "optional", argument.IsOptional, "default", Convert.ToString(argument.DefaultValue, CultureInfo.InvariantCulture)));
            list.Add(Protocol.Map("id", executable.FunctionId, "kind", function.GetType().Name, "label", prefix + function.Label,
                "enabled", function.Enabled, "hidden", function.Hidden, "arguments", arguments));
        }
    }

    public static Dictionary<string, object> DeviceInfo(IFDT2DTMProxy proxy)
    {
        Dictionary<string, object> info = new Dictionary<string, object>();
        try
        {
            object model = Dtm.DeviceModel(proxy);
            foreach (string name in new string[] { "DeviceType", "DeviceCurrentFirmwareVersion", "DeviceCurrentBootloaderVersion", "IsDeviceTypeCheckComplete", "DeviceTypeCheckComplete" })
            {
                PropertyInfo property;
                try { property = Dtm.FindProperty(model.GetType(), name); }
                catch (MissingMemberException) { continue; }
                object value;
                try { value = property.GetValue(model, null); }
                catch (Exception exc) { value = "<" + exc.GetType().Name + ">"; }
                info[name] = value == null ? null : Convert.ToString(value, CultureInfo.InvariantCulture);
            }
            // Best effort: expose any plain-valued property of the device model that names a
            // serial number. The vendor property name is not documented, so this is discovered.
            foreach (PropertyInfo candidate in model.GetType().GetProperties(
                BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic))
            {
                if (candidate.Name.IndexOf("Serial", StringComparison.OrdinalIgnoreCase) < 0 || candidate.GetIndexParameters().Length != 0) continue;
                if (!(candidate.PropertyType == typeof(string) || candidate.PropertyType.IsPrimitive)) continue;
                try
                {
                    object serial = candidate.GetValue(model, null);
                    info[candidate.Name] = serial == null ? null : Convert.ToString(serial, CultureInfo.InvariantCulture);
                }
                catch (Exception) { }
            }
        }
        catch (Exception exc)
        {
            info["error"] = exc.Message;
        }
        return info;
    }

    private static List<object> Parameters(IFDT2DTMProxy proxy)
    {
        object access = Dtm.ParameterAccess(Dtm.DeviceModel(proxy));
        IEnumerable all = (IEnumerable)Dtm.FindProperty(access.GetType(), "AllParameters").GetValue(access, null);
        List<object> list = new List<object>();
        foreach (object parameter in all)
        {
            Dictionary<string, object> row = Protocol.Map("kind", parameter.GetType().Name);
            foreach (string name in new[] { "Id", "Value", "SelectedEntry", "Visible", "IsEditable" })
            {
                PropertyInfo property = parameter.GetType().GetProperty(name, BindingFlags.Instance | BindingFlags.Public);
                if (property == null) continue;
                object value;
                try { value = property.GetValue(parameter, null); } catch { value = "?"; }
                row[name] = Convert.ToString(value, CultureInfo.InvariantCulture);
            }
            PropertyInfo entries = parameter.GetType().GetProperty("Entries");
            if (entries != null)
            {
                List<object> entryRows = new List<object>();
                IEnumerable values = entries.GetValue(parameter, null) as IEnumerable;
                if (values != null)
                    foreach (object entry in values)
                    {
                        Dictionary<string, object> entryRow = new Dictionary<string, object>();
                        foreach (PropertyInfo property in entry.GetType().GetProperties())
                        {
                            object value;
                            try { value = property.GetValue(entry, null); } catch { value = "?"; }
                            entryRow[property.Name] = Convert.ToString(value, CultureInfo.InvariantCulture);
                        }
                        entryRows.Add(entryRow);
                    }
                row["entries"] = entryRows;
            }
            list.Add(row);
        }
        return list;
    }

    private static List<object> Validate(IFDT2DTMProxy proxy)
    {
        List<object> outcomes = new List<object>();
        object model = Dtm.DeviceModel(proxy);
        foreach (MethodInfo method in model.GetType().GetMethods(BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic))
        {
            if (method.Name != "ValidateOfflineDataset") continue;
            ParameterInfo[] parameters = method.GetParameters();
            string signature = "";
            foreach (ParameterInfo p in parameters) signature += p.ParameterType.Name + " " + p.Name + ", ";
            object[] arguments = new object[parameters.Length];
            bool callable = true;
            for (int i = 0; i < parameters.Length; i++)
            {
                if (parameters[i].ParameterType == typeof(bool)) arguments[i] = true;
                else if (parameters[i].ParameterType.IsValueType) callable = false;
                else arguments[i] = null;
            }
            Dictionary<string, object> outcome = Protocol.Map("method", method.ReturnType.Name + " (" + signature + ")");
            outcomes.Add(outcome);
            if (!callable) { outcome["skipped"] = true; continue; }
            try
            {
                object value = method.Invoke(model, arguments);
                outcome["result"] = value == null ? null : Convert.ToString(value, CultureInfo.InvariantCulture);
                if (value != null)
                {
                    List<object> dump = new List<object>();
                    Dump(value, "validate", 3, dump);
                    outcome["dump"] = dump;
                }
            }
            catch (Exception exc)
            {
                while (exc.InnerException != null) exc = exc.InnerException;
                outcome["error"] = exc.GetType().Name + ": " + exc.Message;
            }
        }
        return outcomes;
    }

    public static void Dump(object value, string prefix, int depth, List<object> output)
    {
        if (value == null || depth > 6 || output.Count > 2000) return;
        Type type = value.GetType();
        if (type.IsPrimitive || value is string || type.IsEnum || value is Guid)
        {
            output.Add(prefix + "=" + Convert.ToString(value, CultureInfo.InvariantCulture));
            return;
        }
        IEnumerable list = value as IEnumerable;
        if (list != null)
        {
            int index = 0;
            foreach (object item in list) Dump(item, prefix + "[" + (index++) + "]", depth + 1, output);
            return;
        }
        foreach (PropertyInfo property in type.GetProperties(BindingFlags.Instance | BindingFlags.Public))
        {
            if (property.GetIndexParameters().Length > 0) continue;
            object child;
            try { child = property.GetValue(value, null); } catch { continue; }
            Dump(child, prefix + "." + property.Name, depth + 1, output);
        }
    }
}
