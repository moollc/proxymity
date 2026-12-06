namespace ProxymityHost.Wiring;
public static class CompletionPolicy {
    public static bool StartPage(bool success,string actual,string expected)=>success && string.Equals(actual,expected,StringComparison.Ordinal);
    public static int SelfTestExit(int checksExit,bool reportWritten)=>reportWritten ? checksExit : 1;
}
