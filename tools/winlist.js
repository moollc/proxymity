ObjC.import('CoreGraphics'); ObjC.import('Foundation');
const arr = ObjC.deepUnwrap(ObjC.castRefToObject($.CGWindowListCopyWindowInfo($.kCGWindowListOptionAll, 0)));
const out = arr.filter(w => /proxymity/i.test(String(w.kCGWindowOwnerName)) && w.kCGWindowLayer === 0).map(w => ({id: w.kCGWindowNumber, owner: w.kCGWindowOwnerName, name: w.kCGWindowName, onscreen: w.kCGWindowIsOnscreen, b: w.kCGWindowBounds}));
JSON.stringify(out);
