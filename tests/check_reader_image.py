"""Publishing guard: the exact declared Reader and sign-in handoff images must be immutable and multiarch."""
import json
from pathlib import Path
import re
import subprocess

compose = (Path(__file__).parents[1] / 'runtipi/docker-compose.yml').read_text()
for repo, label in (('browser-reader', 'Reader'), ('browser-handoff', 'Sign-in handoff')):
    match = re.search(r'^    image: (ghcr\.io/humanitylabs-org/%s:[^\s]+)' % repo, compose, re.M)
    if not match:
        raise SystemExit('%s image is missing' % label)
    image = match[1]
    if not re.search(r'@sha256:[a-f0-9]{64}$', image):
        raise SystemExit('Pin the verified %s manifest digest before publishing' % label)
    data = json.loads(subprocess.check_output(['docker', 'buildx', 'imagetools', 'inspect', '--raw', image], text=True))
    architectures = {m.get('platform', {}).get('architecture') for m in data.get('manifests', []) if m.get('platform', {}).get('os') == 'linux'}
    if not {'amd64', 'arm64'} <= architectures:
        raise SystemExit('The exact %s manifest must contain linux/amd64 and linux/arm64' % label)
    print(json.dumps({'image': image, 'architectures': sorted(architectures)}))
