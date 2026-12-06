using System.Globalization;

namespace ProxymityHost.Core;

public readonly record struct MediaRange(int Status,long Offset,long Length) {
    // Match the Mac host: unknown range units get the whole file; malformed bytes ranges get 416.
    public static MediaRange Parse(string? header,long size) {
        if(size<0)throw new ArgumentOutOfRangeException(nameof(size));
        if(string.IsNullOrEmpty(header))return new(200,0,size);
        if(!header.StartsWith("bytes=",StringComparison.Ordinal))return new(200,0,size);
        if(header.Contains(','))return new(416,0,0);
        var spec=header[6..].Split('-');
        if(spec.Length!=2 || (spec[0].Length==0 && spec[1].Length==0))return new(416,0,0);
        static bool Number(string x,out long n) { n=0; return x.Length<=18 && long.TryParse(x,NumberStyles.None,CultureInfo.InvariantCulture,out n) && n>=0; }
        if(spec[0].Length==0) {
            if(!Number(spec[1],out var suffix) || suffix==0 || size==0)return new(416,0,0);
            var length=Math.Min(suffix,size);return new(206,size-length,length);
        }
        if(!Number(spec[0],out var start) || start>=size)return new(416,0,0);
        if(spec[1].Length==0)return new(206,start,size-start);
        if(!Number(spec[1],out var end) || end<start)return new(416,0,0);
        end=Math.Min(end,size-1);return new(206,start,end-start+1);
    }
}
