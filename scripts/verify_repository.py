"""Check registered sources and pinned masters, and reject unregistered release artifacts."""
from pathlib import Path
import json,re
ROOT=Path(__file__).resolve().parents[1]
PAGE_FILES={'01_PRINT.pdf','01_PRINT_300ppi.png','02_MASTER.pdf','02_MASTER.ai',
    '02_MASTER.vectorcraft','03_CUT_ONLY.pdf','03_CUT_ONLY.svg','04_WHITE_INK_MASK.pdf',
    '04_WHITE_INK_MASK_300ppi.png','PREVIEW_NOT_FOR_CUT.pdf','preview.png','cut_detail.png',
    'validation.json','README.md'}
ROOT_FILES={'README.md','LASER_PATH_AUDIT.json','RELEASE_VALIDATION.json','REPOSITORY_AUDIT.json'}

def product_families(config):
    return {rev['family'] for key,rev in config.items() if key.endswith('_revision') and 'family' in rev}

def delivery_output_files(out):
    root=out/'print_delivery'
    if not root.is_dir():return set()
    allowed=set()
    for path in root.rglob('*'):
        if not path.is_file():continue
        rel=path.relative_to(out).as_posix();parts=path.relative_to(root).parts
        if len(parts)==1 and path.suffix=='.zip':
            allowed.add(rel);continue
        if len(parts)!=3 or parts[0].startswith('.'):continue
        package,sub,name=parts
        if sub=='delivery' and (name=='README.md' or re.fullmatch(r'.+_(?:PRINT|CUT_WITH_BLUE|WHITE)\.(?:png|ai)',name)):
            allowed.add(rel)
        elif sub=='review' and name=='overlay.pdf':allowed.add(rel)
        elif sub=='audit' and name=='registration.json':allowed.add(rel)
    return allowed


def output_inventory(out,config=None):
    """Committed release = indexes, assembly views and ZIPs; sheet folders are local build output.

    A sheet folder may be absent (fresh clone, CI) but never partial.
    """
    config=config or json.loads((ROOT/'configs/a3_release.json').read_text(encoding='utf-8'))
    manifest=json.loads((out/'a3_release/manifest.json').read_text(encoding='utf-8'))
    products=product_families(config)
    required={'a3_release/README.md','a3_release/manifest.json'}
    for group in manifest['groups']:
        family=group.split('/')[0]
        required.add(f'a3_release/{family}/README.md')
        if family in products:required.add(f'a3_release/{family}/assembly.png')
        required.add('a3_release/'+group.replace('/','_')+'_A3.zip')
    allowed=required|ROOT_FILES|{'a3_release/A3_VALIDATION.json'}|delivery_output_files(out)
    actual={p.relative_to(out).as_posix() for p in out.rglob('*') if p.is_file()}
    for pages in manifest['groups'].values():
        for page in pages:
            files={page['folder']+'/'+f for f in PAGE_FILES}
            allowed|=files
            if files&actual:required|=files
    unexpected=actual-allowed;missing=required-actual
    if unexpected:raise ValueError('Unregistered output artifacts: '+', '.join(sorted(unexpected)))
    if missing:raise ValueError('Missing release artifacts: '+', '.join(sorted(missing)))
    return sorted(actual)

def main():
    policy=json.loads((ROOT/'configs/repository_inventory.json').read_text(encoding='utf-8'))
    from artifact_hash import artifact_sha256
    from source_pins import verify_inputs
    from verify_a3_release import check_product_master_slots
    from slot_fit import CONFIG,product_revisions
    source_assets=[]
    for asset in policy['preserved_source_assets']:
        assert artifact_sha256(ROOT/asset['file'])==asset['sha256'],('Source asset changed without review',asset['file'])
        source_assets.append(asset['file'])
    registered={a['file'] for a in policy['preserved_source_assets']}
    on_disk={p.relative_to(ROOT).as_posix() for p in (ROOT/'assets').rglob('*') if p.is_file()}
    assert on_disk==registered,('Unregistered source assets',sorted(on_disk^registered))
    scripts={p.name for p in (ROOT/'scripts').glob('*.py')}
    assert scripts==set(policy['active_source_scripts']),('Unregistered scripts',scripts^set(policy['active_source_scripts']))
    pinned=verify_inputs()
    for rev in product_revisions().values():
        for thickness in CONFIG['thicknesses']:
            check_product_master_slots(ROOT/rev['source_dir']/thickness,thickness,rev['slots'])
    files=output_inventory(ROOT/'output')
    report={'date':policy['date'],'errors':[],'current_output_files':files,
        'pinned_masters_sha256_checked':[p.relative_to(ROOT).as_posix() for p in pinned],
        'preserved_source_assets_sha256_checked':source_assets,'physical_cut_test':False,
        'limitations':['Pinned masters are the final product builds; a rebuild must be reviewed and re-pinned.',
        'Temporary generated caches and installed libraries are not repository deliverables.']}
    (ROOT/'output/REPOSITORY_AUDIT.json').write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n',encoding='utf-8',newline='\n')
    print(json.dumps({'pinned_masters':len(pinned),'source_assets':len(source_assets),'current_output_files':len(files),'errors':0}),flush=True)
    return report

if __name__=='__main__':main()
