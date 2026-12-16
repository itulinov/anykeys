"""Check the real Omarchy search result, its pixels and Enter action."""
import json
import os
from pathlib import Path
import subprocess as sp
import time


def output(*args):
    return sp.check_output(args, timeout=6)


def editors():
    return [w['pid'] for w in json.loads(output('hyprctl', '-j', 'clients'))
            if w['mapped'] and Path(f"/proc/{w['pid']}/exe").resolve() == Path('/usr/bin/anykeys')]


def result_row(screen):
    # The query is a substring so it cannot be mistaken for the result.
    output('magick', screen, '-crop', '360x200+332+70', '+repage', '/tmp/row.png')
    rows = output('tesseract', '/tmp/row.png', 'stdout', '--psm', '11', 'tsv').decode().splitlines()
    for row in rows:
        fields = row.split('\t')
        if fields[-1] == 'AnyKeys':
            x, y, w, h = map(int, fields[6:10])
            return x+332, y+70, w, h
    return None


def icon_error(screen, icon, row):
    x, y, _, height = row
    # Search only immediately left of the label on the scale-1 display.
    crop = f'46x32+{x-46}+{y+height//2-16}'
    pixels = output('magick', screen, '-crop', crop, '+repage', '-depth', '8', 'rgb:-')
    if len(pixels) != 46*32*3:
        raise ValueError('Result row outside screenshot')
    bg = '#'+pixels[:3].hex()
    best = 255
    for size in range(16, 25):
        ref = output('magick', icon, '-resize', str(size), '-background', bg,
                     '-alpha', 'remove', '-depth', '8', 'rgb:-')
        for top in range(32-size+1):
            for left in range(46-size+1):
                start = 3*(top*46+left)
                mid = start+3*(2*46+size//2)
                if pixels[mid] < 160:
                    continue
                actual = b''.join(pixels[i:i+size*3] for i in range(start,start+138*size,138))
                error = sum((a-b)**2 for a,b in zip(actual,ref))/len(ref)
                best = min(best, error**.5)
    return best


def main():
    if os.environ.get('ANYKEYS_LAB') != "login" or not __debug__:
        raise SystemExit('Requires nested Hyprland')
    screen = '/proof/menu.png'
    icon = '/usr/share/icons/hicolor/128x128/apps/anykeys.png'
    keyboard = sp.Popen(['/lab/type'], stdin=sp.PIPE, stdout=sp.PIPE, text=True)

    def type_keys(*codes):
        print(*(f'{key} -{key}' for key in codes), 0, file=keyboard.stdin, flush=True)
        assert keyboard.stdout.readline().strip() == 'ok'

    time.sleep(1)
    type_keys(49, 21, 37, 18, 21, 31)  # nykeys
    for _ in range(6):
        time.sleep(.5)
        output('grim', screen)
        row = result_row(screen)
        if row:
            break
    assert row, 'AnyKeys result missing'
    print('AnyKeys', row)
    print('PASS omarchy.discovery')
    error = icon_error(screen, icon, row)
    print('Icon RGB RMSE', error)
    assert error < 30, 'Incorrect menu icon'
    print('PASS omarchy.icon')
    assert not editors(), 'Editor already open'
    type_keys(28)
    for _ in range(80):
        time.sleep(.1)
        pids = editors()
        if pids:
            break
    assert len(pids) == 1, 'Expected one mapped editor after Enter'
    print('Enter -> /usr/bin/anykeys', pids)
    print('PASS omarchy.launch')


if __name__ == '__main__':
    main()
