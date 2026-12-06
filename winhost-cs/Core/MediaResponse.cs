using System.Globalization;

namespace ProxymityHost.Core;

public sealed record MediaResponse(int Status,string Reason,string Headers,Stream Body);
public sealed class MediaResponder(MediaAccess access) {
    private long allowed,denied;
    public long Allowed=>Interlocked.Read(ref allowed);
    public long Denied=>Interlocked.Read(ref denied);
    private MediaResponse Refuse(int code,string reason,string extra="") {
        Interlocked.Increment(ref denied);
        return new(code,reason,$"Content-Length: 0\r\nCache-Control: no-store\r\n{extra}",Stream.Null);
    }
    public async Task<MediaResponse> RespondAsync(string uri,string? range) {
        Stream? stream=await access.OpenAsync(uri);
        if(stream is null)return Refuse(403,"Forbidden");
        try {
            if(!stream.CanRead || !stream.CanSeek) { stream.Dispose();return Refuse(403,"Forbidden"); }
            long size=stream.Length;var r=MediaRange.Parse(range,size);
            if(r.Status==416) { stream.Dispose();return Refuse(416,"Range Not Satisfiable",$"Content-Range: bytes */{size.ToString(CultureInfo.InvariantCulture)}\r\n"); }
            stream.Position=r.Offset;
            string hdr=$"Content-Type: video/quicktime\r\nAccept-Ranges: bytes\r\nContent-Length: {r.Length.ToString(CultureInfo.InvariantCulture)}\r\nCache-Control: no-store\r\n";
            if(r.Status==206)hdr+=$"Content-Range: bytes {r.Offset}-{r.Offset+r.Length-1}/{size}\r\n";
            Interlocked.Increment(ref allowed);
            return new(r.Status,r.Status==206?"Partial Content":"OK",hdr,new RangeStream(stream,r.Length));
        } catch(IOException) { stream.Dispose();return Refuse(403,"Forbidden"); }
    }
}
internal sealed class RangeStream(Stream source,long remaining) : Stream {
    private long left=remaining;
    public override bool CanRead=>true; public override bool CanSeek=>false; public override bool CanWrite=>false;
    public override long Length=>throw new NotSupportedException(); public override long Position {get=>throw new NotSupportedException();set=>throw new NotSupportedException();}
    public override void Flush() { }
    public override int Read(byte[] buffer,int offset,int count) { int n=source.Read(buffer,offset,(int)Math.Min(Math.Min(count,262144),left));left-=n;return n; }
    public override async ValueTask<int> ReadAsync(Memory<byte> buffer,CancellationToken ct=default) { int n=await source.ReadAsync(buffer[..(int)Math.Min(Math.Min(buffer.Length,262144),left)],ct);left-=n;return n; }
    protected override void Dispose(bool disposing) { if(disposing)source.Dispose();base.Dispose(disposing); }
    public override long Seek(long offset,SeekOrigin origin)=>throw new NotSupportedException();
    public override void SetLength(long value)=>throw new NotSupportedException();
    public override void Write(byte[] buffer,int offset,int count)=>throw new NotSupportedException();
}
