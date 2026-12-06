namespace ProxymityHost.Wiring;
public static class FrameProbe {
    public static bool Passed(bool top,bool adapter,bool frameObserved,bool frameBlocked,bool frameLeaked) =>
        top && adapter && frameObserved && frameBlocked && !frameLeaked;
}
