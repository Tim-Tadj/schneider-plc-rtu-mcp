// Protocol v2: one JSON request on stdin; one JSON object per stdout line.
//
// Request:  {"v":2,"id":"..","verb":"export|import|create|online|comm|diagnose",
//            "args":{..},"dialogs":[{"caption":regex,"text":regex,"answer":"ok|yes|no|cancel"}],
//            "timeout_s":300,"host":{"install":"..","resolve_dirs":[..]}}
// Response: {"v":2,"id":"..","event":{"type":..}}   any number, before the end
//           {"v":2,"id":"..","result":{..}}         or
//           {"v":2,"id":"..","error":{"code":..,"message":..,"detail":..}}   exactly one, last
//
// Secrets (the logic application password) arrive only in the request on stdin
// and are never written to an event, a result or stderr.
using System;
using System.Collections;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Text;
using System.Text.RegularExpressions;
using System.Web.Script.Serialization;

internal sealed class BridgeException : Exception
{
    public readonly string Code;
    public readonly Dictionary<string, object> Detail;
    public readonly int ExitCode;

    public BridgeException(string code, string message, Dictionary<string, object> detail, int exitCode)
        : base(message)
    {
        Code = code;
        Detail = detail;
        ExitCode = exitCode;
    }
}

internal sealed class DialogRule
{
    public static readonly string[] Answers = { "ok", "yes", "no", "cancel" };
    private static readonly TimeSpan MatchTimeout = TimeSpan.FromSeconds(1);

    public string CaptionPattern;
    public string TextPattern;
    public string Answer;
    private Regex caption;
    private Regex text;

    public static DialogRule From(object value, int index)
    {
        Dictionary<string, object> map = value as Dictionary<string, object>;
        if (map == null) throw Request.Bad("dialogs[" + index + "] must be an object");
        DialogRule rule = new DialogRule();
        rule.CaptionPattern = Request.OptionalString(map, "caption") ?? "";
        rule.TextPattern = Request.OptionalString(map, "text") ?? "";
        rule.Answer = (Request.OptionalString(map, "answer") ?? "").ToLowerInvariant();
        if (rule.CaptionPattern.Length == 0 && rule.TextPattern.Length == 0)
            throw Request.Bad("dialogs[" + index + "] needs a caption or text pattern");
        if (Array.IndexOf(Answers, rule.Answer) < 0)
            throw Request.Bad("dialogs[" + index + "].answer must be ok, yes, no or cancel");
        try
        {
            const RegexOptions options = RegexOptions.IgnoreCase | RegexOptions.CultureInvariant;
            if (rule.CaptionPattern.Length > 0) rule.caption = new Regex(rule.CaptionPattern, options, MatchTimeout);
            if (rule.TextPattern.Length > 0) rule.text = new Regex(rule.TextPattern, options, MatchTimeout);
        }
        catch (ArgumentException exc)
        {
            throw Request.Bad("dialogs[" + index + "] has an invalid pattern: " + exc.Message);
        }
        return rule;
    }

    public bool Matches(string dialogCaption, string dialogText)
    {
        try
        {
            return (caption == null || caption.IsMatch(dialogCaption ?? "")) &&
                   (text == null || text.IsMatch(dialogText ?? ""));
        }
        catch (RegexMatchTimeoutException)
        {
            return false;
        }
    }
}

internal sealed class Request
{
    public string Id;
    public string Verb;
    public Dictionary<string, object> Args = new Dictionary<string, object>();
    public Dictionary<string, object> Host = new Dictionary<string, object>();
    public List<DialogRule> Dialogs = new List<DialogRule>();
    public double TimeoutSeconds = 300;

    private static readonly string[] Verbs = { "export", "import", "create", "online", "comm", "diagnose" };

    public static BridgeException Bad(string message)
    {
        return new BridgeException("bad_request", message, null, 2);
    }

    public static Request Parse(object parsed)
    {
        Dictionary<string, object> root = parsed as Dictionary<string, object>;
        if (root == null) throw Bad("The request must be one JSON object");
        Request request = new Request();
        object id;
        if (root.TryGetValue("id", out id) && id is string) request.Id = (string)id;
        Protocol.SetId(request.Id);
        object version;
        if (!root.TryGetValue("v", out version) || !(version is int) || (int)version != Protocol.Version)
            throw Bad("Unsupported protocol version; this bridge speaks v" + Protocol.Version);
        if (String.IsNullOrEmpty(request.Id)) throw Bad("The request needs a string id");
        request.Verb = OptionalString(root, "verb");
        if (Array.IndexOf(Verbs, request.Verb) < 0) throw Bad("verb must be one of " + String.Join(", ", Verbs));
        request.Args = OptionalObject(root, "args") ?? request.Args;
        request.Host = OptionalObject(root, "host") ?? request.Host;
        object dialogs;
        if (root.TryGetValue("dialogs", out dialogs) && dialogs != null)
        {
            object[] list = dialogs as object[];
            if (list == null) throw Bad("dialogs must be a list");
            for (int i = 0; i < list.Length; i++) request.Dialogs.Add(DialogRule.From(list[i], i));
        }
        object timeout;
        if (root.TryGetValue("timeout_s", out timeout) && timeout != null)
        {
            double seconds;
            try { seconds = Convert.ToDouble(timeout, CultureInfo.InvariantCulture); }
            catch (Exception) { throw Bad("timeout_s must be a number"); }
            if (seconds <= 0 || seconds > 86400) throw Bad("timeout_s must be between 0 and 86400");
            request.TimeoutSeconds = seconds;
        }
        return request;
    }

    public static string OptionalString(Dictionary<string, object> map, string key)
    {
        object value;
        if (map == null || !map.TryGetValue(key, out value) || value == null) return null;
        string text = value as string;
        if (text == null) throw Bad(key + " must be a string");
        return text;
    }

    public static Dictionary<string, object> OptionalObject(Dictionary<string, object> map, string key)
    {
        object value;
        if (map == null || !map.TryGetValue(key, out value) || value == null) return null;
        Dictionary<string, object> result = value as Dictionary<string, object>;
        if (result == null) throw Bad(key + " must be an object");
        return result;
    }

    public string Required(string key)
    {
        string value = OptionalString(Args, key);
        if (String.IsNullOrEmpty(value)) throw Bad("args." + key + " is required");
        return value;
    }

    public string OptionalArg(string key)
    {
        return OptionalString(Args, key);
    }

    public string FullPath(string key)
    {
        string value = Required(key);
        try { return Path.GetFullPath(value); }
        catch (Exception exc) { throw Bad("args." + key + " is not a valid path: " + exc.Message); }
    }

    public string ExistingFile(string key)
    {
        string path = FullPath(key);
        if (!File.Exists(path)) throw new BridgeException("not_found", "args." + key + " does not exist: " + path, null, 2);
        return path;
    }

    public bool Bool(string key, bool fallback)
    {
        object value;
        if (!Args.TryGetValue(key, out value) || value == null) return fallback;
        if (!(value is bool)) throw Bad("args." + key + " must be true or false");
        return (bool)value;
    }

    public int Int(string key, int fallback, int minimum, int maximum)
    {
        object value;
        if (!Args.TryGetValue(key, out value) || value == null) return fallback;
        int number;
        try { number = Convert.ToInt32(value, CultureInfo.InvariantCulture); }
        catch (Exception) { throw Bad("args." + key + " must be an integer"); }
        if (number < minimum || number > maximum)
            throw Bad("args." + key + " must be between " + minimum + " and " + maximum);
        return number;
    }

    public Dictionary<string, object> Object(string key)
    {
        return OptionalObject(Args, key);
    }

    public string HostString(string key)
    {
        return OptionalString(Host, key);
    }

    public bool HostBool(string key)
    {
        object value;
        return Host.TryGetValue(key, out value) && value is bool && (bool)value;
    }

    public List<string> HostStrings(string key)
    {
        List<string> result = new List<string>();
        object value;
        if (!Host.TryGetValue(key, out value) || value == null) return result;
        object[] list = value as object[];
        if (list == null) throw Bad("host." + key + " must be a list of strings");
        foreach (object item in list)
        {
            string text = item as string;
            if (text == null) throw Bad("host." + key + " must be a list of strings");
            result.Add(text);
        }
        return result;
    }
}

internal static class Protocol
{
    public const int Version = 2;
    private static readonly object Gate = new object();
    private static readonly JavaScriptSerializer Json = new JavaScriptSerializer();
    private static TextWriter stdout;
    private static string id;
    private static bool finished;

    public static void Init()
    {
        Json.MaxJsonLength = Int32.MaxValue;
        StreamWriter writer = new StreamWriter(Console.OpenStandardOutput(), new UTF8Encoding(false));
        writer.AutoFlush = true;
        writer.NewLine = "\n";
        stdout = writer;
        // Anything vendor code prints to Console.Out now reaches stderr instead.
        Console.SetOut(Console.Error);
    }

    public static void SetId(string value)
    {
        lock (Gate) id = value;
    }

    public static Request Read()
    {
        string text;
        using (StreamReader reader = new StreamReader(Console.OpenStandardInput(), new UTF8Encoding(false)))
            text = reader.ReadToEnd();
        object parsed;
        try
        {
            parsed = Json.DeserializeObject(text);
        }
        catch (Exception exc)
        {
            throw Request.Bad("The request is not valid JSON: " + exc.Message);
        }
        return Request.Parse(parsed);
    }

    public static Dictionary<string, object> Map(params object[] pairs)
    {
        Dictionary<string, object> map = new Dictionary<string, object>();
        for (int i = 0; i + 1 < pairs.Length; i += 2) map[(string)pairs[i]] = pairs[i + 1];
        return map;
    }

    public static void Event(string type, params object[] pairs)
    {
        Dictionary<string, object> payload = Map(pairs);
        payload["type"] = type;
        Write("event", payload, false);
    }

    public static bool Result(Dictionary<string, object> result)
    {
        return Write("result", result, true);
    }

    public static bool Error(string code, string message, Dictionary<string, object> detail)
    {
        return Write("error", Map("code", code, "message", message ?? "", "detail", detail), true);
    }

    private static bool Write(string kind, object payload, bool terminal)
    {
        lock (Gate)
        {
            if (finished || stdout == null) return false;
            Dictionary<string, object> line = new Dictionary<string, object>();
            line["v"] = Version;
            line["id"] = id;
            line[kind] = payload;
            string text;
            try
            {
                text = Json.Serialize(Clean(line, 0));
            }
            catch (Exception exc)
            {
                if (!terminal) return false;
                kind = "error";
                line.Remove("result");
                line["error"] = Map("code", "failed", "message", "Result could not be serialised: " + exc.Message, "detail", null);
                text = Json.Serialize(line);
            }
            if (terminal) finished = true;
            stdout.WriteLine(text);
            stdout.Flush();
            return true;
        }
    }

    // Keep the JSON simple and stable: enums and other objects become strings.
    private static object Clean(object value, int depth)
    {
        if (value == null || value is string || value is bool) return value;
        if (value is int || value is long || value is double || value is decimal || value is float ||
            value is short || value is uint || value is ushort || value is ulong || value is byte)
            return value;
        if (depth > 12) return value.ToString();
        IDictionary dictionary = value as IDictionary;
        if (dictionary != null)
        {
            Dictionary<string, object> copy = new Dictionary<string, object>();
            foreach (DictionaryEntry entry in dictionary)
                copy[Convert.ToString(entry.Key, CultureInfo.InvariantCulture)] = Clean(entry.Value, depth + 1);
            return copy;
        }
        IEnumerable list = value as IEnumerable;
        if (list != null)
        {
            List<object> copy = new List<object>();
            foreach (object item in list) copy.Add(Clean(item, depth + 1));
            return copy;
        }
        return Convert.ToString(value, CultureInfo.InvariantCulture);
    }
}
