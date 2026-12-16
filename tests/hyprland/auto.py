from pathlib import Path
import subprocess as sp
import re
xkb = sp.check_output(['xkbcli','compile-keymap','--layout','us,ru'],text=True)
for name,code,letters in [('FK08',74,['F8']),('AD02',25,['w','W','Cyrillic_tse','Cyrillic_TSE']),('AB07',58,['m','M','Cyrillic_softsign','Cyrillic_SOFTSIGN'])]:
    assert re.search(fr'<{name}>\s*= {code};',xkb)
    block = xkb.split('key <'+name+'>',1)[1].split('};',1)[0]
    assert all(re.search(r'\b'+letter+r'\b',block) for letter in letters)
print('XKB us,ru OK',flush=True)
model = Path('tests/hyprland/capture.lua').read_text()
marker = 'print("Модель Lua пройдена")'
assert model.count(marker)==1
extra = """
local count = 0
local disable = install(api,function(n) count=n end)
local function check(n)
    assert(count==n and map=="reset" and maps.reset["code:38+"]==nil)
    for _,t in pairs(timers) do assert(not t.enabled) end
end
for code=9,255 do
    if code~=25 then
        send("74+ 74- "..code.."+ "..code.."-")
        check(0)
    end
end
for b=272,279 do
    send("74+ 74- mouse:"..b.."+")
    check(0)
end
for _,seq in ipairs({"74+ 74-", "74+ 74- 25+ 25-"}) do
    send(seq)
    timers[2000].fire()
    check(0)
end
for _,seq in ipairs({"74+", "74+ 74-", "74+ 74- 25+", "74+ 74- 25+ 25-", "74+ 74- 25+ 58+", "74+ 9+"}) do
    send(seq)
    timers[10000].fire()
    check(0)
end
send("74+ 74-")
local previous = timers[10000]
hooks["hyprland.shutdown"]()
check(0)
for i=1,10000 do
    send("74+ 74+ 74- 25+ 25+ 58+ 58+")
    previous.fire()
    assert(count==i-1)
    send(i%2==0 and "58- 25-" or "25- 58-")
    check(i)
end
disable()
print("10000 sequences, 246 other keys, 8 buttons, timeouts and shutdown OK")
"""
sp.run(['lua','-E','-'],input='package.path="integrations/hyprland/?.lua"\n'+model.replace(marker,extra),text=True,check=True)
