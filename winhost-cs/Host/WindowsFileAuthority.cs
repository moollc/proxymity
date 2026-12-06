using System.ComponentModel;
using System.Runtime.InteropServices;
using System.Text;
using Microsoft.Win32.SafeHandles;
using ProxymityHost.Core;

namespace ProxymityHost;

// This implementation requires independent Windows testing before enabling the host.
internal sealed class WindowsFileAuthority : IMediaFileAuthority {
    private const uint OpenExisting=3, ShareRead=1, ShareAll=7, BackupSemantics=0x02000000, OpenReparse=0x00200000;
    private const uint ReadAttributes=0x80, GenericRead=0x80000000, FileAddFile=2, FileTypeDisk=1, InvalidAttributes=0xffffffff, DirectoryFlag=0x10, ReparseFlag=0x400;
    private const int FileAttributeTagInfoClass=9, FileIdInfoClass=18;
    // FILE_ATTRIBUTE_TAG_INFO and FILE_ID_INFO (VolumeSerialNumber, then the 16-byte FILE_ID_128 as two halves).
    [StructLayout(LayoutKind.Sequential)] private struct FileAttributeTagInfo { public uint Attributes, ReparseTag; }
    [StructLayout(LayoutKind.Sequential)] private struct FileIdInfo { public ulong VolumeSerialNumber, IdLow, IdHigh; }
    [DllImport("kernel32.dll",CharSet=CharSet.Unicode,SetLastError=true)]
    private static extern SafeFileHandle CreateFileW(string name,uint access,uint share,IntPtr security,uint creation,uint flags,IntPtr template);
    [DllImport("kernel32.dll",CharSet=CharSet.Unicode,SetLastError=true)]
    private static extern uint GetFinalPathNameByHandleW(SafeFileHandle file,StringBuilder path,uint length,uint flags);
    [DllImport("kernel32.dll",CharSet=CharSet.Unicode,SetLastError=true)]
    private static extern uint GetLongPathNameW(string shortPath,StringBuilder longPath,uint length);
    [DllImport("kernel32.dll",SetLastError=true)] [return:MarshalAs(UnmanagedType.Bool)]
    private static extern bool GetFileInformationByHandle(SafeFileHandle file,out WinFileInformation information);
    [DllImport("kernel32.dll",EntryPoint="GetFileInformationByHandleEx",SetLastError=true)] [return:MarshalAs(UnmanagedType.Bool)]
    private static extern bool GetAttributeTagInfo(SafeFileHandle file,int infoClass,out FileAttributeTagInfo info,uint size);
    [DllImport("kernel32.dll",EntryPoint="GetFileInformationByHandleEx",SetLastError=true)] [return:MarshalAs(UnmanagedType.Bool)]
    private static extern bool GetIdInfo(SafeFileHandle file,int infoClass,out FileIdInfo info,uint size);
    [DllImport("kernel32.dll",SetLastError=true)] private static extern uint GetFileType(SafeFileHandle file);
    [DllImport("kernel32.dll",CharSet=CharSet.Unicode,SetLastError=true)] private static extern uint GetFileAttributesW(string name);
    private static SafeFileHandle Open(string path,uint access=0,uint share=ShareAll,uint flags=BackupSemantics) {
        var h=CreateFileW(path,access,share,IntPtr.Zero,OpenExisting,flags,IntPtr.Zero);
        if(h.IsInvalid) { var code=Marshal.GetLastWin32Error();h.Dispose();throw new Win32Exception(code); }
        return h;
    }
    private static WinFileInformation Info(SafeFileHandle h) {
        if(!GetFileInformationByHandle(h,out var info))throw new Win32Exception(Marshal.GetLastWin32Error());return info;
    }
    // The reparse tag, read only when the attributes say this is a reparse point (so file systems without the query are
    // never asked). If the query fails the tag is unknown and the caller refuses.
    private static uint ReparseTagOf(SafeFileHandle h,uint attributes) {
        if((attributes&ReparseFlag)==0)return 0;
        if(!GetAttributeTagInfo(h,FileAttributeTagInfoClass,out var t,(uint)Marshal.SizeOf<FileAttributeTagInfo>()))throw new Win32Exception(Marshal.GetLastWin32Error());
        return t.ReparseTag;
    }
    // 128-bit file identity where the volume supports FileIdInfo; otherwise the 64-bit index (same rule for every handle on a volume).
    private static FileIdentity IdentityOf(SafeFileHandle h,WinFileInformation info) =>
        GetIdInfo(h,FileIdInfoClass,out var id,(uint)Marshal.SizeOf<FileIdInfo>()) ? new(id.VolumeSerialNumber,id.IdLow,id.IdHigh) : WindowsPaths.IdentityOf(info);
    private static string FinalPath(SafeFileHandle h,uint flags=0) {
        var buffer=new StringBuilder(32768);uint n=GetFinalPathNameByHandleW(h,buffer,(uint)buffer.Capacity,flags);
        if(n==0 || n>=buffer.Capacity)throw new Win32Exception(Marshal.GetLastWin32Error());return buffer.ToString();
    }
    public string ExpandShortNames(string path) {
        var buffer=new StringBuilder(32768);uint n=GetLongPathNameW(path,buffer,(uint)buffer.Capacity);
        return n==0 || n>=buffer.Capacity ? path : buffer.ToString();
    }
    public IMediaRoot OpenMediaRoot(string root) {
        WindowsPaths.ValidateMediaPath(root);
        SafeFileHandle h=Open(root,ReadAttributes,ShareRead,BackupSemantics);
        try { var info=Info(h);
            if(GetFileType(h)!=FileTypeDisk || (info.Attributes&DirectoryFlag)==0 || !ReparsePolicy.Allowed(info.Attributes,ReparseTagOf(h,info.Attributes)))throw new IOException("Output root is not a regular directory");
            return new RootHandle(h,FinalPath(h,2),FinalPath(h),IdentityOf(h,info)); }
        catch { h.Dispose();throw; }
    }
    public IMediaHandle OpenMediaFile(string candidate) {
        WindowsPaths.ValidateMediaPath(candidate);
        using var identity=Open(candidate,ReadAttributes,ShareRead,OpenReparse);
        var original=Info(identity);
        if(GetFileType(identity)!=FileTypeDisk || (original.Attributes&DirectoryFlag)!=0 || !ReparsePolicy.Allowed(original.Attributes,ReparseTagOf(identity,original.Attributes)))throw new IOException("Media is not a regular file");
        var originalId=IdentityOf(identity,original);
        SafeFileHandle stream=Open(candidate,GenericRead,ShareRead,0);
        try {
            var current=Info(stream);uint tag=ReparseTagOf(stream,current.Attributes);var currentId=IdentityOf(stream,current);
            if(GetFileType(stream)!=FileTypeDisk || (current.Attributes&DirectoryFlag)!=0 || !ReparsePolicy.Allowed(current.Attributes,tag) || !WindowsPaths.SameIdentity(originalId,currentId))throw new IOException("Media changed during open");
            return new MediaHandle(stream,FinalPath(stream,2),FinalPath(stream),current,currentId,tag);
        } catch { stream.Dispose();throw; }
    }
    private sealed class RootHandle(SafeFileHandle handle,string path,string dosPath,FileIdentity identity):IVerifiedRoot {
        public string Path {get;}=path; public string FinalPath {get;}=dosPath; public FileIdentity Identity {get;}=identity;
        public void Dispose()=>handle.Dispose();
    }
    private sealed class MediaHandle(SafeFileHandle handle,string path,string dosPath,WinFileInformation info,FileIdentity identity,uint tag):IVerifiedPageHandle {
        public string FinalPath {get;}=dosPath;
        private SafeFileHandle? file=handle;
        public bool RegularFile => (info.Attributes&DirectoryFlag)==0;
        public bool ReparsePoint => (info.Attributes&ReparseFlag)!=0;
        public uint ReparseTag => tag;
        public uint LinkCount => info.Links;
        public bool HasAncestor(IMediaRoot root) {
            if(root is not RootHandle r)return false;
            // GLOBALROOT takes the NT name the kernel returned for the root handle. The flag below is
            // FILE_FLAG_POSIX_SEMANTICS: with Windows' default (case-insensitive) it does NOT make this lookup case-sensitive.
            // The identity compare after the reopen is what decides, and the NT-path prefix test is case-exact and fails closed.
            try { return WindowsPaths.MatchesPinnedRoot(path,r.Path,identity,r.Identity,rootPath=> {
                using var ancestor=Open(@"\\?\GLOBALROOT"+rootPath,ReadAttributes,ShareRead,BackupSemantics|0x01000000);
                var i=Info(ancestor);
                return ((i.Attributes&DirectoryFlag)!=0,IdentityOf(ancestor,i));
            }); } catch(Win32Exception) { return false; }
        }
        public Stream OpenStream() { var h=file??throw new ObjectDisposedException(nameof(MediaHandle));var s=new FileStream(h,FileAccess.Read,4096,false);file=null;return s; }
        public void Dispose(){file?.Dispose();file=null;}
    }
    public string Canonical(string path) { using var h=Open(path);return FinalPath(h); }
    public bool Directory(string path) { uint a=GetFileAttributesW(path);return a!=InvalidAttributes && (a&DirectoryFlag)!=0; }
    // A chosen folder that carries a reparse point other than a cloud-file tag will be refused as a media root later;
    // say so now in plain words, before the grant, instead of failing quietly when a video is played.
    public string? FolderProblem(string path) {
        try {
            using var h=Open(path,ReadAttributes,ShareRead,BackupSemantics);var info=Info(h);
            return ReparsePolicy.Allowed(info.Attributes,ReparseTagOf(h,info.Attributes)) ? null : ReparsePolicy.PlainMessage;
        } catch(Win32Exception) { return null; }
    }
    public bool Writable(string path) { try { using var h=Open(path,FileAddFile);return true; } catch(Win32Exception) { return false; } }
    public bool RegularFile(string path) { try { using var h=Open(path);var a=Info(h).Attributes;return GetFileType(h)==FileTypeDisk && (a&DirectoryFlag)==0; } catch(Win32Exception) { return false; } }
}
