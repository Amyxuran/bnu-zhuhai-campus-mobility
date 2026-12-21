"""Export one standalone page after publish.py and tidal/run.py."""
import html
from pathlib import Path

root=Path(__file__).resolve().parents[1]
main=(root/'output/发布/校园摆渡车地图.html').read_text(encoding='utf8')
child=(root/'output/潮汐韧性/campus_tidal_merged.html').read_text(encoding='utf8')
src='src="../潮汐韧性/campus_tidal_merged.html"'
if main.count(src)!=1:
    raise ValueError('请先运行 tidal/integrate.py 以接入潮汐韧性页')
start=main.index('<p ',main.index('<article id="tidal"'))
end=main.index('<iframe',start)
main=main[:start]+main[end:]
main=main.replace(src,'srcdoc="'+html.escape(child,quote=True)+'"')
(root/'output/发布/campus_integrated.html').write_text(main,encoding='utf8')
