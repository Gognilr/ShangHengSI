#!/usr/bin/env bash
# V39-Z backend gate. Explicitly isolated hosted runner only; never takes a DB URL or relays host credentials.
# Input: SHSI_Z_CANDIDATE=<40-hex acceptance commit>, SHSI_Z_MODEL_DIR=<existing offline ner/ and embedding/>.
# Exit: 0=pytest actually ran and passed; 78=prerequisite missing; other nonzero=build/test error.
set -Eeuo pipefail
umask 077
[[ ${SHSI_Z_DISPOSABLE:-} == 1 && ${GITHUB_ACTIONS:-} == true && ${RUNNER_ENVIRONMENT:-} == github-hosted && ${RUNNER_OS:-} == Linux ]] || exit 78
[[ ${SHSI_Z_CANDIDATE:-} =~ ^[0-9a-f]{40}$ && -d ${RUNNER_TEMP:?} ]] || exit 78
repo=$(git rev-parse --show-toplevel)
cd "$repo"
[[ $(git rev-parse --verify HEAD^{commit}) == "$SHSI_Z_CANDIDATE" ]] || { echo 'wrong candidate checkout'; exit 78; }
out="$RUNNER_TEMP/v39-z-receipts"
mkdir "$out" # never overwrite a prior run
printf '%s\n' "$SHSI_Z_CANDIDATE" > "$out/candidate.sha"
tmp=$(mktemp -d "$RUNNER_TEMP/v39-z-snapshot.XXXXXXXX")
project=$(basename "$tmp" | tr '[:upper:].' '[:lower:]-')
src="$tmp/source"; mkdir "$src"
# Only tracked frozen files are used, not runner changes or developer files.
git archive --format=tar "$SHSI_Z_CANDIDATE" | tar -x -C "$src"
if ! python3 - "${SHSI_Z_MODEL_DIR:-}" "$src" <<'PY'
import hashlib, os, re, sys
from pathlib import Path
given, source = sys.argv[1:]
expected = {"ner":{"model.onnx","tokenizer.json","tokenizer_config.json","special_tokens_map.json","added_tokens.json","gliner_config.json"},"embedding":{"model.onnx","tokenizer.json"}}
if not given or not Path(given).is_dir(): sys.exit("Offline model input missing: ner/ and embedding/ required")
for folder, names in expected.items():
    target = Path(source)/"backend"/"models"/folder
    records = [line.split() for line in (target/"MANIFEST.sha256").read_text(encoding="ascii").splitlines()]
    if len(records)!=len(names) or {n for h,n in records}!=names: sys.exit("Candidate manifest differs from supported input inventory")
    for digest, name in records:
        orig=Path(given)/folder/name
        if not re.fullmatch("[0-9a-f]{64}",digest) or not orig.is_file() or orig.is_symlink(): sys.exit("Missing or invalid model: "+folder+"/"+name)
        h=hashlib.sha256()
        with orig.open("rb") as inp,(target/name).open("xb") as out:
            while chunk:=inp.read(1<<20): h.update(chunk); out.write(chunk)
        if h.hexdigest()!=digest: sys.exit("Checksum mismatch: "+folder+"/"+name)
    print(folder+": trusted manifest verified")
PY
then
  printf 'NOT_RUN: offline model input missing or SHA mismatch\n' > "$out/pytest.not-run"
  exit 78
fi
db="$project-db"; net="$project-net"; suite="$project-test"
docker build --target test -t "$suite" "$src/backend"
docker build -t "$db" "$src/deploy/db"
docker network create --internal --label "shsi.v39-z=$project" "$net" >/dev/null
# Fail if names already exist; id-based teardown only touches this VM's fixture.
cid=$(docker run -d --network "$net" --name "$db" --label "shsi.v39-z=$project" -e POSTGRES_PASSWORD=synthetic-only "$db")
cleanup() {
  if [[ $(docker inspect --format '{{ index .Config.Labels "shsi.v39-z" }}' "$cid" 2>/dev/null) == "$project" ]]; then docker rm -fv "$cid" >/dev/null || :; fi
  docker network rm "$net" >/dev/null 2>&1 || :
}
trap cleanup EXIT
for _ in $(seq 1 45); do docker exec "$cid" pg_isready -h 127.0.0.1 -U postgres >/dev/null && break; sleep 1; done
docker exec -e PGPASSWORD=synthetic-only "$cid" psql -h 127.0.0.1 -U postgres -XAtqc "SELECT default_version FROM pg_available_extensions WHERE name='vector'" | grep -E '^[0-9]+\.[0-9]+'
mkdir "$tmp/image"; printf 'inert acceptance payload\n' > "$tmp/image/notice"
tag=aireview-web:3.9.1
if docker image inspect "$tag" >/dev/null 2>&1; then echo "refuse to replace existing fixture tag"; exit 78; fi
tar -cf - -C "$tmp/image" notice | docker import - "$tag" >/dev/null
docker save -o "$tmp/synthetic-image.tar" "$tag"
run_suite() {
# Some legacy fixtures generate local files. The only writable source is this disposable git-archive copy.
docker run --rm --network "$net" --label "shsi.v39-z=$project" \
    -e "TEST_DATABASE_URL=postgresql://postgres:synthetic-only@$db:5432/postgres" \
    -e "SHSI_FIXTURE_IMAGE_ID=$(docker image inspect -f '{{.Id}}' "$tag")" -e SHSI_FIXTURE_DOCKER_SAVE=/synthetic-image.tar \
    -v "$tmp/synthetic-image.tar:/synthetic-image.tar:ro" -v "$src:/srv" -v "$out:/receipts" -w /srv/backend \
    "$suite" pytest -q -p no:cacheprovider "$@"
}
# A focused check does not substitute for the unfiltered run below.
run_suite tests/test_tasks_api.py::test_detail_contents tests/test_local_retention.py::test_native_authority_and_actual_archive_splits_server_and_temporary_originals tests/test_revised_docx.py
set +e
run_suite --junitxml=/receipts/tests.xml >"$out/pytest.log" 2>&1
rc=$?
set -e
printf '%s\n' "$rc" > "$out/pytest.exit"
printf 'Raw pytest process exit (independently read): %s\n' "$(cat "$out/pytest.exit")"
# Some fixture code sets umask 077. The job's disposable test container exits before
# the unprivileged runner reads its XML; transfer only that exact regular file, never a directory tree.
if [[ -f "$out/tests.xml" && ! -L "$out/tests.xml" ]]; then
  sudo -n chown --no-dereference "$(id -u):$(id -g)" "$out/tests.xml"
  chmod 0600 "$out/tests.xml"
fi
# Re-read receipt and fail the job if runner timed out, pytest never collected, or pytest returned nonzero.
python3 - "$out" <<'PY'
import pathlib, re, sys, xml.etree.ElementTree as ET
p=pathlib.Path(sys.argv[1]); rc=int((p/"pytest.exit").read_text().strip())
if not (p/"tests.xml").exists(): sys.exit(rc or 1)
root=ET.parse(p/"tests.xml").getroot(); suites=root.findall("testsuite") if root.tag=="testsuites" else [root]
a={k:sum(int(x.get(k,0)) for x in suites) for k in ("tests","errors","failures","skipped")}
print("pytest rc readback:",rc,"cases:",a)
# Only test identifiers: exception payloads can contain paths, fixture text or tokens.
statuses=[]
for case in root.iter("testcase"):
    status=next((n.tag for n in case if n.tag in {"error","failure","skipped"}),None)
    if not status: continue
    base=case.get("classname","")+"::"+case.get("name","").split("[",1)[0]
    if not re.fullmatch(r"[a-zA-Z0-9_.:]{1,240}",base): base="redacted_test_name"
    # Only safe exception type and source line; no raw test arguments or environment values.
    node=next(n for n in case if n.tag==status)
    etype=re.search(r"(?m)^E\s+([A-Za-z_][A-Za-z0-9_.]{0,80}(?:Error|Exception))\b",node.text or "")
    frames=re.findall(r"(?m)^((?:tests|app)/[a-zA-Z0-9_./-]+\.py):([0-9]{1,6}):",node.text or "")
    frames=[file+":"+line for file,line in frames if ".." not in file.split("/")][-3:]
    label=status+" "+base+(" "+etype[1] if etype else "")+(" "+" ".join(frames) if frames else "")
    statuses.append(label)
    if status!="skipped": print(label)
(p/"case-statuses.txt").write_text("\n".join(sorted(set(statuses)))+"\n")
(p/"summary.txt").write_text("candidate="+(p/"candidate.sha").read_text()+"pytest_rc="+str(rc)+"\n"+str(a)+"\n")
sys.exit(rc or int(a["tests"]<=a["skipped"] or a["errors"]!=0 or a["failures"]!=0))
PY
