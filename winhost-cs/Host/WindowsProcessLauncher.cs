using System.Collections;
using System.ComponentModel;
using System.Runtime.InteropServices;
using System.Text;
using Microsoft.Win32.SafeHandles;
using ProxymityHost.Core;

namespace ProxymityHost;

// Compile-only until native paths have been exercised on a Windows PC.
internal sealed class WindowsProcessLauncher(string executable,IReadOnlyList<string> arguments,string workingDirectory,INativeApi? native=null):IProcessLauncher {
    public Task<IChildProcess> LaunchAsync(CancellationToken cancellation) =>
        new WinLaunchCoordinator(()=>new NativeProcessTransaction(native??new Win32Api(),executable,arguments,workingDirectory)).LaunchAsync(cancellation);
}

internal sealed class Win32Api : INativeApi {
    private static Win32Exception Error(string what)=>new(Marshal.GetLastWin32Error(),what);
    private sealed class Attributes(IntPtr pointer):INativeAttributes { public IntPtr Pointer=pointer;public List<IntPtr> Values=new(); }
    public (SafeFileHandle Read,SafeFileHandle Write) CreatePipe() {
        var sa=new WinSecurityAttributes{Length=(uint)Marshal.SizeOf<WinSecurityAttributes>(),InheritHandle=1};
        if(!Native.CreatePipe(out var r,out var w,ref sa,0)) { r?.Dispose();w?.Dispose();throw Error("Could not create pipe"); }
        return(r,w);
    }
    public void SetHandleInformation(SafeFileHandle h,bool inherit) { if(!Native.SetHandleInformation(h,1,inherit?1u:0u))throw Error("Could not isolate inherited pipe handles"); }
    public SafeFileHandle CreateJobObject() { var h=Native.CreateJobObjectW(IntPtr.Zero,null);if(h.IsInvalid){h.Dispose();throw Error("Could not create process job");}return h; }
    public void SetInformationJobObject(SafeFileHandle job) { var limits=new WinJobExtendedLimits();limits.Basic.Flags=0x2000;if(!Native.SetInformationJobObject(job,9,ref limits,(uint)Marshal.SizeOf<WinJobExtendedLimits>()))throw Error("Could not configure process job"); }
    public nuint ProbeAttributeList(int count) { nuint size=0;Native.InitializeProcThreadAttributeList(IntPtr.Zero,count,0,ref size);return size; }
    public INativeAttributes InitializeProcThreadAttributeList(int count,nuint size) {
        IntPtr p=Marshal.AllocHGlobal(checked((int)size));
        if(!Native.InitializeProcThreadAttributeList(p,count,0,ref size)) { int error=Marshal.GetLastWin32Error();Marshal.FreeHGlobal(p);throw new Win32Exception(error,"Could not initialize process attributes"); }
        return new Attributes(p);
    }
    private static void Update(INativeAttributes list,IntPtr key,IReadOnlyList<SafeFileHandle> handles) {
        var a=(Attributes)list;IntPtr values=Marshal.AllocHGlobal(IntPtr.Size*handles.Count);a.Values.Add(values);
        for(int i=0;i<handles.Count;i++)Marshal.WriteIntPtr(values,i*IntPtr.Size,handles[i].DangerousGetHandle());
        if(!Native.UpdateProcThreadAttribute(a.Pointer,0,key,values,(nuint)(IntPtr.Size*handles.Count),IntPtr.Zero,IntPtr.Zero))throw Error("Could not configure process attributes");
    }
    public void UpdateHandleList(INativeAttributes list,IReadOnlyList<SafeFileHandle> handles)=>Update(list,(IntPtr)0x20002,handles);
    public void UpdateJobList(INativeAttributes list,SafeFileHandle job)=>Update(list,(IntPtr)0x2000d,new[]{job});
    public (SafeFileHandle Process,SafeFileHandle Thread) CreateProcessW(string exe,IReadOnlyList<string> args,string cwd,INativeAttributes list,SafeFileHandle input,SafeFileHandle output,SafeFileHandle error) {
        if(!Path.IsPathFullyQualified(exe) || !File.Exists(exe) || !Directory.Exists(cwd))throw new IOException("Python executable or working folder is missing");
        var entries=new SortedDictionary<string,string>(StringComparer.OrdinalIgnoreCase);
        foreach(DictionaryEntry entry in Environment.GetEnvironmentVariables())if(entry.Key is string k && entry.Value is string v && !k.StartsWith('='))entries[k]=v;
        entries["PYTHONUTF8"]="1";entries["PYTHONIOENCODING"]="utf-8";
        string envBlock=string.Concat(entries.Select(kv=>kv.Key+"="+kv.Value+"\0"))+"\0";IntPtr env=Marshal.StringToHGlobalUni(envBlock);
        try {
            var si=new WinStartupInfoEx();si.Startup.Size=(uint)Marshal.SizeOf<WinStartupInfoEx>();si.Startup.Flags=0x100;
            si.Startup.StdInput=input.DangerousGetHandle();si.Startup.StdOutput=output.DangerousGetHandle();si.Startup.StdError=error.DangerousGetHandle();si.Attributes=((Attributes)list).Pointer;
            var command=new StringBuilder(WindowsCommandLine.Quote(exe));foreach(var arg in args)command.Append(' ').Append(WindowsCommandLine.Quote(arg));
            const uint flags=0x4|0x08000000|0x400|0x80000;
            if(!Native.CreateProcessW(exe,command,IntPtr.Zero,IntPtr.Zero,true,flags,env,cwd,ref si,out var pi))throw Error("Could not create suspended backend");
            return(new SafeFileHandle(pi.Process,true),new SafeFileHandle(pi.Thread,true));
        } finally { Marshal.FreeHGlobal(env); }
    }
    public bool IsProcessInJob(SafeFileHandle p,SafeFileHandle j) { if(!Native.IsProcessInJob(p,j,out bool result))throw Error("Could not verify backend process job");return result; }
    public void ResumeThread(SafeFileHandle h) { if(Native.ResumeThread(h)==uint.MaxValue)throw Error("Could not start backend thread"); }
    public void TerminateProcess(SafeFileHandle h) { if(!Native.TerminateProcess(h,1))throw Error("Could not stop backend process"); }
    public void CloseHandle(SafeFileHandle h)=>h.Dispose();
    public void DeleteProcThreadAttributeList(INativeAttributes list) { var a=(Attributes)list;Native.DeleteProcThreadAttributeList(a.Pointer);foreach(var p in a.Values)Marshal.FreeHGlobal(p);Marshal.FreeHGlobal(a.Pointer); }
    public Stream OpenPipeStream(SafeFileHandle h,FileAccess access)=>new FileStream(h,access,4096,false);
    public Task<bool> WaitAsync(SafeFileHandle p,TimeSpan timeout)=>Task.Run(()=>{uint ms=timeout.TotalMilliseconds<0?0:(uint)Math.Min(timeout.TotalMilliseconds,uint.MaxValue-1);uint r=Native.WaitForSingleObject(p,ms);if(r==0)return true;if(r==0x102)return false;throw Error("Could not wait for backend");});
    public uint GetExitCodeProcess(SafeFileHandle p) { if(!Native.GetExitCodeProcess(p,out uint r))throw Error("Could not read backend exit status");return r; }
    public void TerminateJobObject(SafeFileHandle job) { if(!Native.TerminateJobObject(job,1))throw Error("Could not stop backend job"); }
    public IReadOnlyList<int> QueryJobProcessIds(SafeFileHandle job) {
        const int max=1024;int size=8+IntPtr.Size*max;IntPtr p=Marshal.AllocHGlobal(size);
        try {
            if(!Native.QueryInformationJobObject(job,3,p,(uint)size,out _))throw Error("Could not inspect owned process job");
            uint total=(uint)Marshal.ReadInt32(p),returned=(uint)Marshal.ReadInt32(p,4);
            if(total!=returned || returned>max)throw new IOException("Owned process list was incomplete");
            var ids=new List<int>((int)returned);
            for(int i=0;i<returned;i++) { long id=Marshal.ReadIntPtr(p,8+i*IntPtr.Size).ToInt64();if(id>0 && id<=int.MaxValue)ids.Add((int)id); }
            return ids;
        } finally { Marshal.FreeHGlobal(p); }
    }
    private static class Native {
        [DllImport("kernel32.dll",SetLastError=true)] [return:MarshalAs(UnmanagedType.Bool)] internal static extern bool QueryInformationJobObject(SafeFileHandle job,int kind,IntPtr buffer,uint length,out uint returnLength);
        [DllImport("kernel32.dll",SetLastError=true)] [return:MarshalAs(UnmanagedType.Bool)] internal static extern bool CreatePipe(out SafeFileHandle read,out SafeFileHandle write,ref WinSecurityAttributes attributes,uint size);
        [DllImport("kernel32.dll",SetLastError=true)] [return:MarshalAs(UnmanagedType.Bool)] internal static extern bool SetHandleInformation(SafeFileHandle h,uint mask,uint flags);
        [DllImport("kernel32.dll",CharSet=CharSet.Unicode,SetLastError=true)] internal static extern SafeFileHandle CreateJobObjectW(IntPtr attributes,string? name);
        [DllImport("kernel32.dll",SetLastError=true)] [return:MarshalAs(UnmanagedType.Bool)] internal static extern bool SetInformationJobObject(SafeFileHandle job,int kind,ref WinJobExtendedLimits info,uint length);
        [DllImport("kernel32.dll",SetLastError=true)] [return:MarshalAs(UnmanagedType.Bool)] internal static extern bool InitializeProcThreadAttributeList(IntPtr list,int count,uint flags,ref nuint size);
        [DllImport("kernel32.dll",SetLastError=true)] [return:MarshalAs(UnmanagedType.Bool)] internal static extern bool UpdateProcThreadAttribute(IntPtr list,uint flags,IntPtr attribute,IntPtr value,nuint size,IntPtr previous,IntPtr returned);
        [DllImport("kernel32.dll")] internal static extern void DeleteProcThreadAttributeList(IntPtr list);
        [DllImport("kernel32.dll",CharSet=CharSet.Unicode,SetLastError=true)] [return:MarshalAs(UnmanagedType.Bool)] internal static extern bool CreateProcessW(string app,StringBuilder command,IntPtr processAttributes,IntPtr threadAttributes,[MarshalAs(UnmanagedType.Bool)] bool inherit,uint flags,IntPtr environment,string cwd,ref WinStartupInfoEx startup,out WinProcessInformation info);
        [DllImport("kernel32.dll",SetLastError=true)] [return:MarshalAs(UnmanagedType.Bool)] internal static extern bool IsProcessInJob(SafeFileHandle process,SafeFileHandle job,[MarshalAs(UnmanagedType.Bool)] out bool result);
        [DllImport("kernel32.dll",SetLastError=true)] internal static extern uint ResumeThread(SafeFileHandle thread);
        [DllImport("kernel32.dll",SetLastError=true)] [return:MarshalAs(UnmanagedType.Bool)] internal static extern bool TerminateProcess(SafeFileHandle process,uint code);
        [DllImport("kernel32.dll",SetLastError=true)] [return:MarshalAs(UnmanagedType.Bool)] internal static extern bool TerminateJobObject(SafeFileHandle job,uint code);
        [DllImport("kernel32.dll",SetLastError=true)] internal static extern uint WaitForSingleObject(SafeFileHandle process,uint milliseconds);
        [DllImport("kernel32.dll",SetLastError=true)] [return:MarshalAs(UnmanagedType.Bool)] internal static extern bool GetExitCodeProcess(SafeFileHandle process,out uint code);
    }
}
