import hashlib
import json
from pathlib import Path
import uuid


def generate(root):
    data = json.loads(Path('extension/default.json').read_text())
    data['revision'] = str(uuid.uuid4())
    data['rules'][0].update(name='Тест', text='AnyKeys-'+uuid.uuid4().hex)
    directory = root/'home/test/.config/anykeys'
    directory.mkdir(parents=True)
    (root/'lab').mkdir()
    with (root/'lab/user.sha').open('w') as sums:
        for name in ('config.json','last-good.json'):
            path = directory/name
            path.write_text(json.dumps(data,ensure_ascii=False))
            print(hashlib.sha256(path.read_bytes()).hexdigest(), ' /'+str(path.relative_to(root)),file=sums)
    return data


if __name__=='__main__':
    import sys
    generate(Path(sys.argv[1]))
