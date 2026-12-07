// Comm verb: set CommDTM (or x70) offline dataset parameters and save the
// project. The host treats this as PHYSICAL: the CommDTM parameters decide how
// the next online session reaches the controller.
//
// args: project, target (comm|x70), set {parameter id: value}
using System;
using System.Collections.Generic;
using System.Globalization;
using System.Reflection;
using System.Runtime.CompilerServices;
using FdtDtm.Sample.ProjectService;
using FdtDtm.Sample.ProjectService.Interface;
using Fdt.Dtm.Functions;
using OEMFDTContainer.Runtime;
using TSF.CBS.FdtDtm.FdtContainerService;

internal static class Comm
{
    [MethodImpl(MethodImplOptions.NoInlining)]
    public static Dictionary<string, object> Run(Request request)
    {
        string projectPath = request.ExistingFile("project");
        string target = request.OptionalArg("target") ?? "comm";
        if (target != "comm" && target != "x70") throw Request.Bad("args.target must be comm or x70");
        Dictionary<string, object> values = request.Object("set");
        if (values == null || values.Count == 0) throw Request.Bad("args.set must name at least one parameter");
        Dictionary<string, string> changes = new Dictionary<string, string>();
        foreach (KeyValuePair<string, object> pair in values)
        {
            if (pair.Value == null || pair.Value is Dictionary<string, object> || pair.Value is object[])
                throw Request.Bad("args.set." + pair.Key + " must be a scalar");
            changes[pair.Key] = Convert.ToString(pair.Value, CultureInfo.InvariantCulture);
        }
        Dictionary<string, object> result = new Dictionary<string, object>();
        result["target"] = target;
        Frame.Run(projectPath, null, result, delegate(FrameContext context)
        {
            // Keep the controller DTM open while the CommDTM changes, as RemoteConnect does.
            List<IDTMProxy> controllers = new List<IDTMProxy>();
            try
            {
                foreach (IDTMListItem item in context.Items(Dtm.X70)) controllers.Add(item.OpenDTM());
                List<IDTMListItem> targets = context.Items(target == "x70" ? Dtm.X70 : Dtm.CommDtm);
                if (targets.Count != 1)
                    throw new BridgeException("unsupported_project", "Expected exactly one " + target + " DTM; found " + targets.Count, null, 1);
                using (IDTMProxy proxy = targets[0].OpenDTM())
                    result["changes"] = Set((IFDT2DTMProxy)proxy, changes);
            }
            finally
            {
                foreach (IDTMProxy controller in controllers) controller.Dispose();
            }
            return Completion.SaveAndReopen;
        });
        return result;
    }

    public static void WaitUntilRunning(IFDT2DTMProxy proxy)
    {
        Dtm.Pump(delegate { return proxy.DTMState == DTMStateEnum.running || proxy.DTMState == DTMStateEnum.communicationSet; }, 90000);
        System.Threading.Thread.Sleep(2000);
        Dtm.Pump(delegate { return false; }, 3000);
    }

    private static List<object> Set(IFDT2DTMProxy proxy, Dictionary<string, string> changes)
    {
        WaitUntilRunning(proxy);
        object model = Dtm.DeviceModel(proxy);
        object access = Dtm.ParameterAccess(model);
        MethodInfo getParameter = access.GetType().GetMethod("GetParameter", new[] { typeof(string) });
        List<object> applied = new List<object>();
        foreach (KeyValuePair<string, string> change in changes)
        {
            object parameter = getParameter.Invoke(access, new object[] { change.Key });
            if (parameter == null)
                throw new BridgeException("unknown_parameter", "Unknown DTM parameter: " + change.Key, null, 2);
            PropertyInfo valueProperty = parameter.GetType().GetProperty("Value", BindingFlags.Instance | BindingFlags.Public);
            object before = valueProperty.GetValue(parameter, null);
            valueProperty.SetValue(parameter, Convert.ChangeType(change.Value, valueProperty.PropertyType, CultureInfo.InvariantCulture), null);
            applied.Add(Protocol.Map("id", change.Key, "before", Convert.ToString(before, CultureInfo.InvariantCulture),
                "after", Convert.ToString(valueProperty.GetValue(parameter, null), CultureInfo.InvariantCulture)));
        }
        MethodInfo saveDataset = null;
        for (Type t = model.GetType(); t != null && saveDataset == null; t = t.BaseType)
            saveDataset = t.GetMethod("SaveOfflineDatasetWithTransaction",
                BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.DeclaredOnly, null, Type.EmptyTypes, null);
        if (saveDataset != null) saveDataset.Invoke(model, null);
        proxy.Save();
        return applied;
    }
}
