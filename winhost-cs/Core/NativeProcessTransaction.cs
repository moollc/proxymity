using Microsoft.Win32.SafeHandles;

namespace ProxymityHost.Core;

public interface INativeAttributes { }
public interface INativeApi {
    (SafeFileHandle Read,SafeFileHandle Write) CreatePipe();
    void SetHandleInformation(SafeFileHandle handle,bool inheritable);
    SafeFileHandle CreateJobObject();
    void SetInformationJobObject(SafeFileHandle job);
    nuint ProbeAttributeList(int count);
    INativeAttributes InitializeProcThreadAttributeList(int count,nuint size);
    void UpdateHandleList(INativeAttributes list,IReadOnlyList<SafeFileHandle> handles);
    void UpdateJobList(INativeAttributes list,SafeFileHandle job);
    (SafeFileHandle Process,SafeFileHandle Thread) CreateProcessW(string executable,IReadOnlyList<string> arguments,string cwd,INativeAttributes list,SafeFileHandle stdin,SafeFileHandle stdout,SafeFileHandle stderr);
    bool IsProcessInJob(SafeFileHandle process,SafeFileHandle job);
    void ResumeThread(SafeFileHandle thread);
    void TerminateProcess(SafeFileHandle process);
    void CloseHandle(SafeFileHandle handle);
    void DeleteProcThreadAttributeList(INativeAttributes list);
    Stream OpenPipeStream(SafeFileHandle handle,FileAccess access);
    Task<bool> WaitAsync(SafeFileHandle process,TimeSpan timeout);
    uint GetExitCodeProcess(SafeFileHandle process);
    void TerminateJobObject(SafeFileHandle job);
    IReadOnlyList<int> QueryJobProcessIds(SafeFileHandle job);
}

// The same transaction runs with a Win32 adapter and a recording fake.
public sealed class NativeProcessTransaction(INativeApi api,string executable,IReadOnlyList<string> arguments,string cwd):IWinLaunchTransaction {
    private SafeFileHandle? inputRead,inputWrite,outputRead,outputWrite,errorRead,errorWrite,job,process,thread;
    private bool committed,aborted;
    public void CreatePipes() {
        (inputRead,inputWrite)=api.CreatePipe();(outputRead,outputWrite)=api.CreatePipe();(errorRead,errorWrite)=api.CreatePipe();
        api.SetHandleInformation(inputWrite,false);api.SetHandleInformation(outputRead,false);api.SetHandleInformation(errorRead,false);
    }
    public void CreateJob() { job=api.CreateJobObject();api.SetInformationJobObject(job); }
    public void CreateSuspended() {
        var size=api.ProbeAttributeList(2);if(size==0 || size>1048576)throw new InvalidOperationException("Could not size process attributes");
        var list=api.InitializeProcThreadAttributeList(2,size);
        try {
            api.UpdateHandleList(list,new[]{inputRead!,outputWrite!,errorWrite!});api.UpdateJobList(list,job!);
            (process,thread)=api.CreateProcessW(executable,arguments,cwd,list,inputRead!,outputWrite!,errorWrite!);
        } finally { api.DeleteProcThreadAttributeList(list); }
    }
    public void AssignJob() { if(!api.IsProcessInJob(process!,job!))throw new InvalidOperationException("Could not verify backend process job"); }
    public void Resume()=>api.ResumeThread(thread!);
    private void Close(ref SafeFileHandle? h) { if(h is not null) { var owned=h;h=null;api.CloseHandle(owned); } }
    public IChildProcess Commit() {
        Close(ref inputRead);Close(ref outputWrite);Close(ref errorWrite);Close(ref thread);
        var result=new NativeChild(api,process!,job!,inputWrite!,outputRead!,errorRead!);
        process=job=inputWrite=outputRead=errorRead=null;committed=true;return result;
    }
    public void Abort() { if(!aborted) { aborted=true;if(process is not null)api.TerminateProcess(process); } }
    public ValueTask DisposeAsync() {
        if(!committed)Abort();
        Close(ref inputRead);Close(ref inputWrite);Close(ref outputRead);Close(ref outputWrite);Close(ref errorRead);Close(ref errorWrite);Close(ref thread);Close(ref process);Close(ref job);
        return ValueTask.CompletedTask;
    }
}
public interface IJobProcessSource { IReadOnlyList<int> JobProcessIds(); }
public sealed class NativeChild: IChildProcess, IJobProcessSource {
    private readonly INativeApi api;private readonly SafeFileHandle process,job,input,output,error;
    public Stream Stdin {get;} public Stream Stdout {get;} public Stream Stderr {get;}
    public NativeChild(INativeApi api,SafeFileHandle process,SafeFileHandle job,SafeFileHandle input,SafeFileHandle output,SafeFileHandle error) {
        this.api=api;this.process=process;this.job=job;this.input=input;this.output=output;this.error=error;
        Stdin=api.OpenPipeStream(input,FileAccess.Write);Stdout=api.OpenPipeStream(output,FileAccess.Read);Stderr=api.OpenPipeStream(error,FileAccess.Read);
    }
    public Task<bool> WaitAsync(TimeSpan timeout)=>api.WaitAsync(process,timeout);
    public uint ExitCode=>api.GetExitCodeProcess(process);
    public IReadOnlyList<int> JobProcessIds()=>api.QueryJobProcessIds(job);
    public void KillTree()=>api.TerminateJobObject(job);
    public async ValueTask DisposeAsync() {
        await Stdin.DisposeAsync();await Stdout.DisposeAsync();await Stderr.DisposeAsync();
        api.CloseHandle(job);api.CloseHandle(process);
    }
}
