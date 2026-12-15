import sys,os,subprocess,re
# every non-system dylib dependency resolves in-bundle; min OS
A=sys.argv[1]; bad=0; mx={}
import struct
def slices(b):
    m=struct.unpack('>I',b[:4])[0]
    if m==0xcafebabe:
        n=struct.unpack('>I',b[4:8])[0]
        for i in range(n):
            c,_,o,s,_=struct.unpack('>5I',b[8+20*i:28+20*i])
            if c==0x100000c: yield b[o:o+s]
    elif b[:4]==b'\xcf\xfa\xed\xfe': yield b
for d,_,fs in os.walk(A):
    for f in fs:
        p=os.path.join(d,f)
        with open(p,'rb') as h: mg=h.read(4)
        if mg not in(b'\xcf\xfa\xed\xfe',b'\xca\xfe\xba\xbe'): continue
        sl=list(slices(open(p,'rb').read()))
        if not sl: print('NO ARM64',p); continue
        b=sl[0]
        if struct.unpack('<I',b[4:8])[0]!=0x100000c: print('NOT ARM',p)
        n=struct.unpack('<I',b[16:20])[0]; o=32; deps=[];rp=[];sig=False
        for _ in range(n):
            c,s=struct.unpack('<2I',b[o:o+8]); x=b[o:o+s]
            st=lambda: x[struct.unpack('<I',x[8:12])[0]:].split(b'\0')[0].decode()
            if c in(0xc,0x80000018,0x8000001f): deps.append(st())
            if c==0x8000001c: rp.append(st())
            if c==0x32: 
                v=struct.unpack('<I',x[12:16])[0]; mx.setdefault((v>>16,v>>8&255),[]).append(p)
            if c==0x1d: sig=True
            o+=s
        if not sig: print('unsigned',p)
        for q in deps:
            if q.startswith(('/usr/lib','/System')): continue
            ld=lambda r:r.replace('@loader_path',d).replace('@executable_path',A+'/Contents/MacOS')
            c=[ld(r)+q[6:] for r in rp] if q.startswith('@rpath') else [ld(q)]
            if not any(os.path.exists(z) for z in c): print('MISSING',p[len(A):],q)
print('minos',sorted((k,len(v)) for k,v in mx.items()))
