using System.Runtime.InteropServices;

namespace ProxymityHost.Core;
[StructLayout(LayoutKind.Sequential)] public struct WinSecurityAttributes { public uint Length; public IntPtr Descriptor; public int InheritHandle; }
[StructLayout(LayoutKind.Sequential,CharSet=CharSet.Unicode)] public struct WinStartupInfo {
    public uint Size; public IntPtr Reserved,Desktop,Title; public uint X,Y,XSize,YSize,XChars,YChars,Fill,Flags; public ushort Show,Reserved2;
    public IntPtr ReservedPtr,StdInput,StdOutput,StdError;
}
[StructLayout(LayoutKind.Sequential)] public struct WinStartupInfoEx { public WinStartupInfo Startup; public IntPtr Attributes; }
[StructLayout(LayoutKind.Sequential)] public struct WinProcessInformation { public IntPtr Process,Thread; public uint ProcessId,ThreadId; }
[StructLayout(LayoutKind.Sequential)] public struct WinJobBasicLimits {
    public long ProcessTime,JobTime; public uint Flags; public UIntPtr MinimumWorkingSet,MaximumWorkingSet; public uint ActiveProcessLimit;
    public UIntPtr Affinity; public uint PriorityClass,SchedulingClass;
}
[StructLayout(LayoutKind.Sequential)] public struct WinIoCounters { public ulong ReadOps,WriteOps,OtherOps,ReadBytes,WriteBytes,OtherBytes; }
[StructLayout(LayoutKind.Sequential)] public struct WinJobExtendedLimits {
    public WinJobBasicLimits Basic; public WinIoCounters Io; public UIntPtr ProcessMemory,JobMemory,PeakProcessMemory,PeakJobMemory;
}
