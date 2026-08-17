import gc, sys, av, psutil
from av.codec.context import Flags2
path, mode = sys.argv[1], sys.argv[2]
P = psutil.Process()
rss = lambda: P.memory_info().rss / 1024**2
gc.collect(); base = rss()
c = av.open(path)
st = c.streams.video[0]
st.codec_context.flags2 |= Flags2.export_mvs
for i, f in enumerate(c.decode(st)):
    if mode == "touch":
        f.side_data
    if i >= 239:
        break
c.close(); gc.collect()
print(f"PyAV {av.__version__} mode={mode}: RSS +{rss()-base:.0f} MB")
