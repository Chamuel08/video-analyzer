# Accessing `frame.side_data` retains the frame until GC (reference cycle)

## Summary

Touching the `frame.side_data` property creates a reference cycle
(`Frame` → `_SideDataContainer` → `SideData` → `Frame`). Because the cycle
can only be broken by the garbage collector, **every frame whose
`side_data` was accessed keeps its full pixel buffer alive** until the
next `gc.collect()`.

For a 1080p stream this is ~3.7 MB retained per frame. Decoding 240
frames while touching `side_data` grows RSS by ~847 MB — almost exactly
the raw pixel size of those frames (240 × 1920 × 1080 × 1.5 = 712 MB).

## Reproduction

```python
import gc, sys, av, psutil
from av.codec.context import Flags2

path, mode = sys.argv[1], sys.argv[2]   # mode: touch | skip
P = psutil.Process()
rss = lambda: P.memory_info().rss / 1024**2

gc.collect(); base = rss()
c = av.open(path)
st = c.streams.video[0]
st.codec_context.flags2 |= Flags2.export_mvs   # not required, see below
for i, f in enumerate(c.decode(st)):
    if mode == "touch":
        f.side_data          # attribute access only
    if i >= 239:
        break
c.close(); gc.collect()
print(f"PyAV {av.__version__} mode={mode}: RSS +{rss()-base:.0f} MB")
```

```
$ python repro.py video.h264 skip
PyAV 15.1.0 mode=skip:  RSS +37 MB
$ python repro.py video.h264 touch
PyAV 15.1.0 mode=touch: RSS +847 MB
```

## Notes

- **Merely accessing the property is enough.** Iterating, indexing
  (`side_data[0]`) and `side_data.get(key)` all produce the same number —
  it is not about how the data is read.
- **`export_mvs` is not required.** Without the flag it still grows by
  744 MB; the flag only changes which side data exists.
- Each variant must be measured in a **separate process**: run several in
  one process and the earlier run's freed memory gets reused by the later
  one, which makes some variants look leak-free.

## Cause

`av/sidedata/sidedata.pyx`:

```cython
cdef class SideData(Buffer):
    def __init__(self, sentinel, Frame frame, int index):
        self.frame = frame          # SideData -> Frame

cdef class _SideDataContainer:
    def __init__(self, Frame frame):
        self.frame = frame          # container -> Frame
        for i in range(self.frame.ptr.nb_side_data):
            data = wrap_side_data(frame, i)
            self._by_index.append(data)     # container -> SideData
```

`Frame.side_data` caches the container on the frame, closing the loop.
`gc.get_referrers(frame)` confirms it, listing `SideData` and
`SideDataContainer` among the referrers.

## Workaround

Calling `gc.collect()` periodically bounds it. Measured on the same
240-frame decode (RSS increase, wall time unchanged at 0.7 s):

| gc interval | RSS |
|---|---|
| never | +744 MB |
| every 8 frames | +48 MB |
| every 16 frames | +72 MB |
| every 64 frames | +217 MB |

## Suggestion

`SideData` only needs the frame to keep the underlying buffer alive and to
reach `frame.ptr.side_data[index]`. If the strong reference were replaced
by something that does not close the cycle (e.g. holding only the
`AVBufferRef`, or making the container weakly reference the frame), the
frames would be released by reference counting alone.

Environment: PyAV 15.1.0, Python 3.14, macOS arm64 (also expected on other
platforms since the cause is Python-level).
