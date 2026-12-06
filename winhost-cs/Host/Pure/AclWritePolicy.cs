namespace ProxymityHost.Wiring;

// Common = an ordinary allow or deny ACE. Object, compound, callback-less audit or any other kind is Common=false and is refused.
public readonly record struct AclAce(string Sid,bool Allow,uint Mask,bool Common=true);
public sealed record AclInfo(string Owner,bool HasDacl,IReadOnlyList<AclAce> Entries);
public interface IAclProvider {
    string UserSid { get; }
    bool Exists(string path,bool directory);
    AclInfo Read(string path,bool directory); // throws when the ACL cannot be read: the check then fails closed
}
public static class AclWritePolicy {
    // Conservative: an untrusted allow ACE for any modifying right is refused,
    // even if another ACE might deny it for a particular token.
    // 0x2 write data/add file, 0x4 append/add subdir, 0x10 write EA, 0x40 delete child, 0x100 write attributes,
    // 0x10000 DELETE, 0x40000 WRITE_DAC, 0x80000 WRITE_OWNER, 0x10000000 GENERIC_ALL, 0x40000000 GENERIC_WRITE.
    public const uint Modify=0x2|0x4|0x10|0x40|0x100|0x10000|0x40000|0x80000|0x10000000|0x40000000;
    private static bool Trusted(string sid,string user)=>sid==user || sid=="S-1-5-18" || sid=="S-1-5-32-544";
    public static bool Safe(string owner,string user,bool hasDacl,IEnumerable<AclAce> entries) =>
        hasDacl && Trusted(owner,user) && !entries.Any(a=>!a.Common || (a.Allow && (a.Mask&Modify)!=0 && !Trusted(a.Sid,user)));
}

// Where the install lives. The exe sits at <prefix>\app\native (installed) or in any folder (fixture); the prefix is
// the exe folder's grandparent in the first case, the exe folder itself otherwise. Host and self-test use this one rule.
public static class InstallLayout {
    public static string Root(string exeDir) {
        string d=WinPathLite.Normalize(exeDir) ?? throw new ArgumentException("The program folder is not an absolute path");
        string? app=WinPathLite.Parent(d), prefix=app is null ? null : WinPathLite.Parent(app);
        if(prefix is not null && WinPathLite.Same(WinPathLite.FileName(d),"native") && WinPathLite.Same(WinPathLite.FileName(app!),"app"))return prefix;
        return d;
    }
}

public static class InstallAclCheck {
    // Folders: prefix, prefix\app, prefix\app\native, the exe folder, the data folder. Page: in each of those that holds one.
    public static IReadOnlyList<(string Path,bool Directory)> Targets(string exeDir,string dataDir) {
        string root=InstallLayout.Root(exeDir), exe=WinPathLite.Normalize(exeDir)!;
        var dirs=new List<string>{root,WinPathLite.Combine(root,"app"),WinPathLite.Combine(root,"app","native")};
        if(!dirs.Any(d=>WinPathLite.Same(d,exe)))dirs.Add(exe);
        var list=new List<(string,bool)>();
        foreach(var d in dirs){list.Add((d,true));list.Add((WinPathLite.Combine(d,HostArgs.PageName),false));}
        list.Add((WinPathLite.Normalize(dataDir) ?? throw new ArgumentException("The data folder is not an absolute path"),true));
        return list;
    }
    public static CheckOutcome Run(IAclProvider acl,string exeDir,string dataDir) {
        try {
            foreach(var (path,directory) in Targets(exeDir,dataDir)) {
                if(!acl.Exists(path,directory))continue;
                var r=One(acl,path,directory);if(r.Status!=CheckStatus.Pass)return r;
            }
            return CheckOutcome.Pass("Install, page and data folders have no untrusted modifying ACEs");
        } catch(Exception e) { return CheckOutcome.Fail("Could not verify access: "+e.GetType().Name); }
    }
    public static CheckOutcome One(IAclProvider acl,string path,bool directory) {
        try {
            var i=acl.Read(path,directory);
            return AclWritePolicy.Safe(i.Owner,acl.UserSid,i.HasDacl,i.Entries)
                ? CheckOutcome.Pass("No untrusted modifying allow ACEs")
                : CheckOutcome.Fail((directory?"Folder":"Page")+" may be writable by another principal; secure it before use: "+path);
        } catch(Exception e) { return CheckOutcome.Fail("Could not verify access: "+e.GetType().Name); }
    }
}
