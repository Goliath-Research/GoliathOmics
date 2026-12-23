#!/usr/bin/env bash
# Container start command for the goliath-worker RunPod template.
# Paste the bash -lc line below into the template, as one command.
# In deployment (GH_TOKEN unset), boots directly from /work/goliath
# (current/runtime-bundle/deploy/runpod/goliath-worker-bootstrap.sh, then
# bin/goliath-worker-start.sh). In development (GH_TOKEN set), downloads
# deploy/runpod/goliath-worker-bootstrap.sh from the newest non-draft,
# non-prerelease goliathomics-* release (or GOLIATH_RELEASE_TAG) and execs it.
# Exec replaces this shell so the bootstrap TERM trap is PID 1; otherwise a
# pod stop's SIGTERM is ignored. On failure it execs /start.sh so sshd and
# Jupyter stay up.
bash -lc 'set +x;f=$(python3 -c "import os,sys,json,base64,re,urllib.request as u;e=os.getenv;t=e(\"GH_TOKEN\") or e(\"GITHUB_TOKEN\") or \"\";p=\"deploy/runpod/goliath-worker-bootstrap.sh\";w=e(\"GOLIATH_ROOT\") or \"/work/goliath\";s=\"\" if t else next((x for x in(w+\"/current/runtime-bundle/\"+p,w+\"/bin/goliath-worker-start.sh\") if os.path.isfile(x)),\"\");s and (print(s),sys.exit(0));r=e(\"GOLIATH_GITHUB_REPO\") or \"Goliath-Research/GoliathOmics\";g=e(\"GOLIATH_RELEASE_TAG\") or \"\";a=(e(\"GOLIATH_GITHUB_API\") or \"https://api.github.com\").rstrip(\"/\");assert t and chr(10) not in t and chr(13) not in t and re.fullmatch(\"[A-Za-z0-9._-]+/[A-Za-z0-9._-]+\",r);h={\"Authorization\":\"Bearer \"+t};q=lambda n:json.load(u.urlopen(u.Request(a+n,headers=h),timeout=60));g=g or next((i[\"tag_name\"] for i in q(\"/repos/\"+r+\"/releases?per_page=100\") if isinstance(i,dict) and not i.get(\"draft\") and not i.get(\"prerelease\") and str(i.get(\"tag_name\") or \"\").startswith(\"goliathomics-\")),\"\");assert re.fullmatch(\"goliathomics-[A-Za-z0-9._+-]+\",g);b=base64.b64decode(q(\"/repos/\"+r+\"/contents/\"+p+\"?ref=\"+g)[\"content\"]);assert b\"goliath-worker\" in b;f=\"/tmp/goliath-worker-bootstrap.sh\";open(f,\"wb\").write(b);print(f)")&&exec bash "$f" "$@"||{ echo goliath-stub-failed >&2;exec "${GOLIATH_START_KEEPALIVE:-/start.sh}";}'
