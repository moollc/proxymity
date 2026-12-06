using System.Text;
using System.Text.Json;

namespace ProxymityHost.Core;

// Launch must return only after the child is suspended, assigned to a kill-on-close
// job, and resumed. Failure must end the child before raising an exception.
public interface IProcessLauncher { Task<IChildProcess> LaunchAsync(CancellationToken cancellation); }
public interface IChildProcess : IAsyncDisposable {
    Stream Stdin { get; }
    Stream Stdout { get; }
    Stream Stderr { get; }
    Task<bool> WaitAsync(TimeSpan timeout);
    void KillTree();
}

public sealed class BackendProtocol : IAsyncDisposable {
    public const int MaximumLine=2097152, MaximumRequest=8192;
    private static readonly UTF8Encoding Utf8=new(false,true);
    private readonly IChildProcess child;
    private readonly SemaphoreSlim exchange=new(1,1);
    private readonly Task stderr;
    private readonly Stream bufferedOut;
    private readonly Action<string> log;
    private bool disposed;
    private BackendProtocol(IChildProcess child,Action<string> log) { this.child=child;this.log=log;bufferedOut=new BufferedStream(child.Stdout,8192);stderr=DrainError(); }
    public static async Task<BackendProtocol> StartAsync(IProcessLauncher launcher,Action<string> log,CancellationToken cancel=default) => new(await launcher.LaunchAsync(cancel),log);
    private async Task DrainError() {
        var buf=new byte[4096];
        try { int n;while((n=await child.Stderr.ReadAsync(buf))>0)log(Encoding.UTF8.GetString(buf,0,n)); }
        catch(IOException) { } catch(ObjectDisposedException) { }
    }
    // One serialized exchange prevents a late response being attributed to another request.
    public async Task<string> ExchangeAsync(string json,CancellationToken cancel=default) {
        byte[] data=Utf8.GetBytes(json);
        if(data.Length>MaximumRequest || json.Contains('\n') || json.Contains('\r'))throw new InvalidDataException("Invalid backend request");
        using(JsonDocument.Parse(json)) { }
        await exchange.WaitAsync(cancel);
        try {
            await child.Stdin.WriteAsync(data,cancel);await child.Stdin.WriteAsync(new byte[]{10},cancel);await child.Stdin.FlushAsync(cancel);
            return await ReadLineAsync(bufferedOut,MaximumLine,cancel);
        } catch { child.KillTree(); throw; } finally { exchange.Release(); }
    }
    public static async Task<string> ReadLineAsync(Stream stream,int limit,CancellationToken cancel=default) {
        if(limit<0)throw new ArgumentOutOfRangeException(nameof(limit));
        using var buffer=new MemoryStream();var one=new byte[1];
        while(true) {
            int n=await stream.ReadAsync(one.AsMemory(),cancel);
            if(n==0)throw new EndOfStreamException("Backend closed before a complete reply");
            if(one[0]==10)break;
            if(buffer.Length>=limit)throw new InvalidDataException("Backend reply too large");
            buffer.WriteByte(one[0]);
        }
        string result=Utf8.GetString(buffer.ToArray());
        using(JsonDocument.Parse(result)) { }
        return result;
    }
    public async Task ShutdownAsync(TimeSpan grace) {
        if(disposed)return;disposed=true;
        await child.Stdin.DisposeAsync();
        if(!await child.WaitAsync(grace))child.KillTree();
        await child.DisposeAsync();
        try { await stderr; } catch(IOException) { } catch(ObjectDisposedException) { }
    }
    public async ValueTask DisposeAsync() { await ShutdownAsync(TimeSpan.FromSeconds(3)); exchange.Dispose(); }
}
