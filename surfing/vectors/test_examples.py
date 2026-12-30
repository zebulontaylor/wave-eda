"""Prove benchmark graphs against RTL, then check each answer with direct arithmetic."""

from hashlib import sha256
import json
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
import unittest

from surfing.lower import compile_region
from . import generate


EDA=Path(__file__).resolve().parents[2]
RTL=EDA.parent/"wave-array/rtl"
CPU=EDA.parent/"wave-rv32/rtl"
LOWER=EDA/"surfing/lower"


def dot(a,b):
    return sum(((a>>k)&15)*((b>>k)&15) for k in range(0,16,4))


def tiled(x):
    return sum(dot(x>>(16*r),x>>(32+16*c))<<(10*(2*r+c))
               for r in (0,1) for c in (0,1))


def distance(x):
    bits=x^(x>>12)
    return sum(((bits>>(3*i))&7).bit_count()<<(2*i) for i in range(4))


def independent(x):
    mode,b,a=x&1,(x>>1)&15,x>>5
    total=a+(b^(15*mode))+mode
    return ((a&b).bit_count()&1)|(total<<1)


def cases(temp):
    # The extra fixture permutes the launch ports, packs two output banks,
    # and uses a data-dependent inversion. It has no generator special case.
    rtl=temp/"combined.sv"
    rtl.write_text("""
module combined(input clk, input [3:0] a, b, input mode,
                output reg [4:0] total, output reg parity);
    reg [3:0] ax, bx;
    reg mx;
    always @(posedge clk) begin
        ax <= a;
        bx <= b;
        mx <= mode;
        total <= {1'b0,ax} + {1'b0,bx ^ {4{mx}}} + mx;
        parity <= ^(ax & bx);
    end
endmodule
""")
    manifest=temp/"combined.json"
    manifest.write_text(json.dumps(dict(top="combined", clock="clk",
                                        launch=["mode","b","a"],capture=["parity","total"])))
    front=EDA/"frontend"
    yield manifest,[rtl],independent
    yield front/"parity.json",[RTL/"parity.sv"],lambda x:x.bit_count()&1
    yield front/"small_hd.json",[RTL/"small_hd.sv"],distance
    yield LOWER/"add32.json",[LOWER/"add32.sv"],lambda x:(x>>32)+(x&0xffffffff)
    yield front/"dot4.json",[RTL/"dot4.sv"],lambda x:dot(x,x>>16)
    yield front/"sll.json",[CPU/"sll.sv"],lambda x:(x<<(x>>32))&0xffffffff
    yield front/"tiled.json",[RTL/"dot4.sv",RTL/"tiled.sv"],tiled


def measure(manifest,sources,expected):
    g=compile_region(manifest,sources,optimize=True,score="cells")
    out=dict(graph=g["name"],inputs=len(g["inputs"]),outputs=len(g["outputs"]),
             gates=len(g["nodes"]),depth=g["depth"],
             sources={p.name:sha256(p.read_bytes()).hexdigest() for p in [manifest,*sources]})
    used=set()
    train=None
    for phase in ("training","holdout"):
        data,info=generate(g,training=train)
        rows=[tuple(int(v,16) for v in line.split()) for line in data.splitlines()]
        if any(expected(x)!=y for x,y in rows):
            raise AssertionError(f"{g['name']} {phase} reference mismatch")
        if not used.isdisjoint(x for x,y in rows):
            raise AssertionError(f"{g['name']} reused a training word")
        used.update(x for x,y in rows)
        if phase=="training":
            train=data
        out[phase]=dict(vectors=data.decode("ascii").splitlines(),**info)
    return out


@unittest.skipUnless(shutil.which("yosys"),"Yosys required for RTL equivalence proofs")
class Examples(unittest.TestCase):
    def test_proved_examples(self):
        with TemporaryDirectory() as path:
            for manifest,sources,check in cases(Path(path)):
                with self.subTest(example=manifest.stem):
                    record=measure(manifest,sources,check)
                    for stage in ("training","holdout"):
                        entry=record[stage]
                        self.assertEqual(entry["count"],6)
                        self.assertEqual(entry["output_coverage"],record["outputs"])
                        self.assertTrue(entry["qualified"])
                        self.assertEqual(len(entry["coverage"]["transitions"]),5)


if __name__=="__main__":
    if sys.argv[1:]==["--report"]:
        with TemporaryDirectory() as path:
            print(json.dumps([measure(*item) for item in cases(Path(path))],indent=2,sort_keys=True))
    else:
        unittest.main()
