using System.Security.AccessControl;
using System.Security.Principal;
using ProxymityHost.Wiring;

namespace ProxymityHost;

// The Windows side of the ACL checks. The decisions (which paths, which ACEs) are in Host/Pure/AclWritePolicy.cs and tested
// with a fake provider on the Mac; this class only reads real security descriptors.
internal sealed class WindowsAclProvider : IAclProvider {
    public string UserSid { get { using var identity=WindowsIdentity.GetCurrent();return identity.User?.Value ?? throw new InvalidOperationException("No user SID"); } }
    public bool Exists(string path,bool directory)=>directory ? Directory.Exists(path) : File.Exists(path);
    public AclInfo Read(string path,bool directory) {
        FileSystemSecurity acl=directory ? new DirectoryInfo(path).GetAccessControl(AccessControlSections.Access|AccessControlSections.Owner)
            : new FileInfo(path).GetAccessControl(AccessControlSections.Access|AccessControlSections.Owner);
        var raw=new RawSecurityDescriptor(acl.GetSecurityDescriptorBinaryForm(),0);
        string owner=raw.Owner?.Value ?? throw new InvalidOperationException("No owner SID");
        var entries=new List<AclAce>();
        // Walk the raw DACL (inherited and inherit-only entries included). GetAccessRules would silently drop object and
        // compound ACEs; here anything that is not an ordinary allow or deny ACE is kept as Common=false and refused.
        if(raw.DiscretionaryAcl is { } dacl)
            foreach(GenericAce ace in dacl) entries.Add(Convert(ace));
        return new AclInfo(owner,raw.DiscretionaryAcl is not null,entries);
    }
    private static AclAce Convert(GenericAce ace) {
        if(ace is CommonAce common && (common.AceQualifier==AceQualifier.AccessAllowed || common.AceQualifier==AceQualifier.AccessDenied))
            return new AclAce(common.SecurityIdentifier.Value,common.AceQualifier==AceQualifier.AccessAllowed,unchecked((uint)common.AccessMask));
        return new AclAce("",false,0,false);
    }
}
internal static class WindowsInstallAcl {
    private static readonly WindowsAclProvider Provider=new();
    // One folder (the user-data folders).
    public static CheckOutcome Check(string path) => InstallAclCheck.One(Provider,path,true);
    // Host start and self-test: install prefix, app, app\native, exe folder, the page, and the data folder.
    public static CheckOutcome CheckStartup(string exeDir,string dataDir) => InstallAclCheck.Run(Provider,exeDir,dataDir);
}
