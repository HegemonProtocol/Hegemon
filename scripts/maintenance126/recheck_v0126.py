"""Local v0.12.6 receipt and cross-host checker. No authority to publish."""
import hashlib, json, os, sys, subprocess, tarfile, zipfile
from pathlib import Path
q = Path(__file__).resolve().parent
root = Path.cwd()
sys.path.insert(0,str(q/"controller/scripts"))
import qualify_v0126 as controller
import check_v012_release as release
import package_v012_candidate as package
import qualify_v012_isolated as intake
import v012_authorization as gate
import v012_isolated as isolated
import v012_maintenance as maintenance
import v012_reward as reward
import v012_blake3
import check_v012_ntime_inventory as inventory_policy
from v012_authorization import encode, parse, require, sha

info=controller.candidate_source()
pins=info["pins"]
policy=release.load_module("check_private_spend_launch_authorization")
def read(p): return parse(p.read_bytes())
def write(p, data):
    with p.open('xb') as f: f.write(encode(data)+b"\n")

def measure():
    # Derive only the obligation list of the preceding review model.
    # Measured source and native inventory for this review are independent.
    snapshot, records = gate.material(root, dict(info, inventory_sha256=info['historical_inventory_sha256']),policy)
    require(not records, "unexpected production decision")
    result=maintenance.subject(snapshot)
    source_paths={s.split('  ',1)[-1] for s in (root/release.INVENTORY).read_text().splitlines()}
    tracked=set(controller.git("ls-files","-z").decode().split("\0")[:-1])
    require(source_paths <= tracked,"missing historical native input")
    source_paths |= {s for s in tracked if s.endswith('.rs') and s.startswith(("node/", "wallet/", "walletd/", "network/", "crypto/"))}
    require(len(source_paths)==597 and len(tracked)==7272,"unexpected path roster")
    inventory={s:release.digest(root/s) for s in sorted(source_paths)}
    result["historical_inventory_sha256"]=result.pop("inventory_sha256")
    rows=[dict(path=name,sha256=release.digest(root/name)) for name in sorted(tracked)]
    canonical=inventory_policy.native_inputs((root/release.INVENTORY).read_bytes(),rows)
    require(canonical==b"".join((digest+"  "+name+"\n").encode() for name,digest in inventory.items()),"tracked inventory differs")
    require(sha(canonical)=="7154bbd9cdb9f59caf4fa578d8348362549b585131a7e0b478018d7705bb1d29" and
            sha(encode(inventory))=="8219706f2b57d29d28c211bf0382a9d16878dee0ae75d52f3cdc83f379c4261b","independent measurement mismatch")
    result["inventory_sha256"]=sha(canonical)
    result["inventory_json_sha256"]=sha(encode(inventory))
    result["build_origins"]={triple: ("Local Apple silicon, Rust 1.91.1" if label=="macos-arm64"
        else "HegemonProtocol/Hegemon GitHub Actions run 52850164098, attempt 1, controller 3a927f749d95044a9f3f14548d96a02f8a1a9f4b")
        for triple,label in intake.LABELS.items()}
    result["maintenance"]["historical_frozen_sha256"]=result["maintenance"].pop("frozen_sha256")
    result.update(product_version="0.12.6",producer="HegemonProtocol/Hegemon GitHub Actions (Linux, Windows, Intel Mac) and local Apple silicon",
                  source_head=info['source_head'],source_index_tree=info['source_index_tree'],
                  source_tree_sha256=info['source_tree_sha256'],measurement_sha256=info["measurement_sha256"],
                  production_authorized=False, publishable=False,
                  review_schema="hegemon.v0126.pending-maintenance-review.v1")
    return result, inventory
subject, inventory = measure()
reward.BLAKE3=v012_blake3.digest
if sys.argv[1]=='measure':
    print("Measured", len(inventory),"inputs,",len(subject["lifecycle"]),"lifecycle requirements,", len(subject["source_cases"]), "source observations")
    sys.exit(0)

output=Path(sys.argv[2]).resolve()
inputs=Path(sys.argv[1]).resolve()
output.mkdir(exist_ok=False, parents=True)
write(output/'subject.json',subject)
write(output/'native-inventory.json',inventory)
with (output/'smzl-build-inputs.sha256').open('xb') as f:
    f.write(b''.join((v+'  '+k+'\n').encode() for k,v in inventory.items()))
dest=output/gate.RECORDS
dest.mkdir(parents=True)
mapping={}
descriptors={}
bindings={}
for target,label in intake.LABELS.items():
    if len(sys.argv)>3 and label not in sys.argv[3:]: continue
    products_dir=inputs/label
    def unique(pattern):
        matches=list(products_dir.rglob(pattern))
        require(len(matches)==1,"missing or duplicate "+pattern)
        return matches[0]
    mf=unique("hegemon-release-artifacts.json")
    m=read(mf)
    for k in ("source_head","source_index_tree","source_tree_sha256","cargo_lock_sha256"):
        require(m[k]==info[k],"source mismatch "+k)
    products=gate.product_record(m)
    hashes=gate.check_products(products,target,info["cargo_lock_sha256"])
    rel=read(unique("smzl-candidate.json"))
    require(rel["version"]=="0.12.6" and not rel["publishable"] and not rel["production_authorized"] and
            rel["cargo_net_offline"] and rel["artifact_manifest_sha256"]==release.digest(mf) and
            rel["versions"]=={n:n+" 0.12.6" for n in hashes}, "invalid version receipt")
    assets=read(unique(f"hegemon-release-assets-{label}.json"))
    require(all(assets[k]==m[k] for k in ("source_head","source_index_tree","source_tree_sha256","target_triple","cargo_lock_sha256"))
            and assets["source_manifest_sha256"]==release.digest(mf) and len(assets["assets"])==4, "unbound distribution manifest")
    for entry,original in zip(assets["assets"],products["artifacts"]):
        require(all(entry[k]==original[k] for k in ("binary","package","native_format","size","sha256")), "asset drift")
        name=entry["name"]
        require(entry["checksum_name"]==name+".sha256" and unique(entry["checksum_name"]).read_text().strip().split()==[entry["sha256"],name],"bad product sidecar")
    qual=read(unique("qualification.json"))
    receipt=read(unique("receipt.json"))
    require(qual["status"]=="PASS_PACKAGED_GENESIS_AND_PROOFS" and
            qual["node_sha256"]==receipt["node_sha256"]==hashes["hegemon-node"] and
            qual["backend_positive"]==receipt["cases_verified"]==5 and
            qual["backend_negative"]==30 and receipt["execution_harness"]["actual_owned_runs"]==35 and
            receipt["processes_reaped"] is True and receipt["relation_digest"]==pins["relation_digest"] and
            qual["identity"]==pins and not qual["production_authorized"] and not qual["publishable"],"backend or network evidence")
    qualpath=unique("qualification.json").parent
    for name,digest in qual["evidence"].items():
        require((qualpath/name).resolve().is_relative_to(qualpath) and release.digest(qualpath/name)==digest,"native evidence "+name)
    require(read(qualpath/"source.json")==info, "source receipt mismatch")
    record=qual["package"]
    require(record==read(qualpath/"package.json") and record["artifact_manifest_sha256"]==release.digest(mf) and
            receipt["artifact_manifest_sha256"]==release.digest(mf) and record["candidate_sha256"]==release.digest(unique("smzl-candidate.json")),
            "artifact manifest mismatch")
    archive=unique(f"hegemon-v0.12.6-{target}.tar.gz")
    require(record["sha256"]==release.digest(archive) and
            Path(str(archive)+".sha256").read_bytes()==f"{record['sha256']}  {archive.name}\n".encode(),"unbound archive")
    with tarfile.open(archive,'r:gz') as tar:
        require(all(m.isfile() and 0<=m.size<300000000 for m in tar),"bad member")
        files={f.name:tar.extractfile(f).read() for f in tar}
        require(len(files)==len(tar.getmembers()) and files["UNPUBLISHED.txt"]==package.MARKER,"bad marker")
        sums=files.pop("SHA256SUMS")
        require(sums=="".join(f"{sha(b)}  {n}\n" for n,b in sorted(files.items())).encode(),"internal checksums")
        for name in (release.PINS,release.MANIFEST,package.NOTES):
            require(files[name]==(root/name).read_bytes(),name)
        require(files["provenance/hegemon-release-artifacts.json"]==mf.read_bytes() and files["provenance/smzl-candidate.json"]==unique("smzl-candidate.json").read_bytes(),"archive provenance")
        for item in products['artifacts']:
            name=item['binary']
            ext='.exe' if 'windows' in target else ''
            binary=files['bin/'+name+ext]
            require(sha(binary)==hashes[name] and len(binary)==item['size'] and unique(name+'-'+label+ext).read_bytes()==binary,"binary mismatch "+name)
            package.previous.base.native(binary,label)
    launch=read(qualpath/'launcher.json')
    require(len(launch['checks'])==56 and launch['smoke']['stopped'], "launcher incomplete")
    h0=read(qualpath/"ordinary.json")
    h0.update(scope_sha256=sha(encode([subject,products])),node_sha256=hashes['hegemon-node'],pins=pins)
    bound,scope=gate.packaged_h0(subject,target,products,h0)
    require(bound==hashes,"unbound products")
    write(output/(label+"-products.json"),products)
    write(output/("maintenance-"+label+"-h0.json"),h0)
    if len(sys.argv)>3:
        print("Checked packaged native products and genesis", label, record["sha256"])
        continue
    folder=unique('isolated.json').parent
    summary=read(folder/"summary.json")
    require(summary['source_head']==info['source_head'] and summary['source_index_tree']==info['source_index_tree']
            and summary['label']==label and summary['platform']==target and summary['record_count']==267
            and summary['controller_sha256']==release.digest(q/'controller/scripts/paid.py'),"paid evidence mismatch")
    expected_job={} if label=="macos-arm64" else dict(GITHUB_JOB="build", GITHUB_RUN_ATTEMPT="1", GITHUB_RUN_ID="52850164098", GITHUB_SHA="3a927f749d95044a9f3f14548d96a02f8a1a9f4b")
    require(summary["job"]==expected_job, "conflicting or missing producer evidence")
    require(summary["host_sha256"]==release.digest(folder/"isolated.json"),"paid host receipt mismatch")
    require(all(summary["steps"][phase]["exit"]==summary["steps"][phase]["build_exit"]==0 for phase in ("capture","replay")),"failed test process")
    descriptors[target]=intake.prepare(folder,dest,label,scope,target,hashes)
    mapping[target]=dict(label=label,sha256=record['sha256'],archive=archive.name,products=hashes,
                         checks=56, proofs=35,records=267,scope=scope)
    bindings[target]=(hashes,scope,summary)
if len(sys.argv)>3: sys.exit(0)
evidence=gate.Evidence(output,{gate.RECORDS+p.name for p in dest.iterdir()})
seen=set()
for target,pin in descriptors.items():
    hashes,scope,summary=bindings[target]
    result=isolated.verify(gate,policy,reward,subject,scope,target,hashes,evidence,evidence.read(pin),seen,decision=False)
    require(result==summary['history'],"history differs")
    mapping[target]['payment_result']=result
require(not evidence.unused and controller.candidate_source()==info,"unconsumed evidence or source drift")
write(output/'verification.json',dict(source=info,platforms=mapping,descriptors=descriptors,
      production_authorized=False,publishable=False,independent_review="pending"))
print("Verified 16 products, 4 packaged H0 runs and 4 distinct paid histories.")

