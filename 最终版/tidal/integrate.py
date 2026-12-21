"""Add a navigation entry to the source template and an existing published HTML.

This is optional and idempotent. It never regenerates search/validation outputs.
Creates a backup before the first modification; all assets stay local.
"""
from pathlib import Path
import argparse

ROOT = Path(__file__).resolve().parents[1]
LINK = '<a href="#tidal">潮汐韧性</a>'
PAGE = '''<article id="tidal" data-page hidden style="width:min(1488px,98%);padding:12px 0">
<p style="font-size:13px;margin:0 0 10px">同一课表下的库存、候车与调运对照 · <a href="../潮汐韧性/campus_tidal_merged.html" target="_blank" rel="noopener">独立打开</a></p>
<iframe title="潮汐与韧性配对实验" src="../潮汐韧性/campus_tidal_merged.html" loading="lazy" style="width:100%;height:calc(100dvh - 135px);min-height:600px;border:0;border-radius:12px"></iframe>
</article>'''


def integrate(path, dry_run=False):
    if not path.exists():
        return 'missing'
    source = path.read_text(encoding='utf8')
    if 'id="tidal"' in source and LINK in source:
        return 'already integrated'
    if 'id="tidal"' in source or LINK in source:
        raise ValueError(f'Partial integration detected: {path}; inspect before modifying')
    nav = '<a href="#simulation">地图仿真</a>'
    anchor = '<main id="simulation" data-page hidden>'
    if source.count(nav) != 1 or source.count(anchor) != 1:
        raise ValueError(f'Template structure changed: {path}; integrate manually')
    revised = source.replace(nav, nav+LINK).replace(anchor, PAGE+'\n'+anchor)
    if not dry_run:
        backup=path.with_suffix(path.suffix+'.before_tidal')
        if backup.exists():
            raise ValueError(f'Backup already exists: {backup}; inspect before modifying')
        backup.write_bytes(path.read_bytes())
        path.write_text(revised, encoding='utf8')
    return 'verified' if dry_run else 'integrated'


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--dry-run', action='store_true')
    args=parser.parse_args()
    if not (ROOT/'output/潮汐韧性/campus_tidal_merged.html').exists():
        raise SystemExit('Run tidal/run.py first, or copy the supplied output/潮汐韧性 directory.')
    for path in [ROOT/'map.template.html', ROOT/'output/发布/校园摆渡车地图.html']:
        print(path.name, integrate(path,args.dry_run))


if __name__=='__main__':
    main()
