"""Verify bit ordering, disjointness and failure paths without any build files."""

from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from surfing.lower import Rail, balance
from surfing.lower.pipeline import digest
from . import generate, write
from .model import evaluate, parse, planes, read_training


def graph(inputs, outputs, gates):
    return balance("unit", [f"x{i}" for i in range(inputs)],
                   [f"y{i}" for i in range(len(outputs))], gates, outputs)


def adder(width):
    gates = {}
    result = []
    for j in range(width):
        args = [Rail(j), Rail(j+width)]
        if j:
            args.append(carry)
        index = len(gates)+2*width
        gates[index] = ("sxor3" if j else "sxor"), args
        gates[index+1] = ("smaj" if j else "sand"), args
        result.append(Rail(index))
        carry = Rail(index+1)
    return graph(2*width, [*result,carry], gates)


def decoder(width, targets):
    gates, outputs = {}, []
    for value in targets:
        literals = [Rail(i, not (value>>i)&1) for i in range(width)]
        last = literals[0]
        for x in literals[1:]:
            gate = len(gates)+width
            gates[gate] = "sand", [last,x]
            last = Rail(gate)
        outputs.append(last)
    return graph(width, outputs, gates)


class Vectors(unittest.TestCase):
    def test_inversions_and_joint_rail_evaluation(self):
        expected={
            "sbuf": (1,lambda a: a),
            "sand": (2,lambda a,b: a and b),
            "sxor": (2,lambda a,b: a!=b),
            "smaj": (3,lambda a,b,c: a+b+c>=2),
            "sxor3": (3,lambda a,b,c: (a+b+c)%2),
        }
        for kind,(n,reference) in expected.items():
            words=list(range(1<<n))
            for mask in words:
                args=[Rail(i,bool(mask>>i&1)) for i in range(n)]
                g=graph(n,[Rail(n),~Rail(n)],{n:(kind,args)})
                _,_,outputs=planes(g,words)
                for x in words:
                    y=int(reference(*[(x^mask)>>i&1 for i in range(n)]))
                    self.assertEqual(evaluate(g,x)[0],2-y)
                    self.assertEqual([v>>x&1 for v in outputs],[y,1-y])

    def test_disjoint_carry_chains(self):
        for width in (4,9,32):
            g=adder(width)
            training,report=generate(g)
            holdout,independent=generate(g,training=training)
            self.assertEqual(sha256(training).hexdigest(),independent["training_sha256"])
            self.assertEqual(report["canonical_graph_sha256"],digest(g))
            seen=set()
            for data,result in ((training,report),(holdout,independent)):
                rows=read_training(g,data)
                self.assertTrue(seen.isdisjoint(x for x,y in rows))
                seen.update(x for x,y in rows)
                for x,y in rows:
                    self.assertEqual(y,(x&((1<<width)-1))+(x>>width))
                cov=result["coverage"]
                self.assertEqual((result["count"],result["output_coverage"]),(6,width+1))
                self.assertEqual((cov["output_rises"],cov["output_falls"]),(width+1,width+1))
                self.assertEqual(cov["longest_majority_chain"],width-1)
                self.assertEqual(cov["longest_sensitized_logic"],width)
                self.assertTrue(any(t["output_flips"]==width+1 and t["changed_inputs"]==1
                                    for t in cov["transitions"]))
                self.assertGreater(cov["asymmetric"]["isolated_pins"],0)
                self.assertEqual(cov["wire_transitions"],sum(cov["wire_transition_counts"].values()))

    def test_disjoint_tiny_domains(self):
        g=graph(2,[Rail(2)],{2:("sxor",[Rail(0),Rail(1)])})
        train,report=generate(g)
        holdout,test=generate(g,training=train)
        bank=lambda data:{x for x,y in read_training(g,data)}
        self.assertEqual(len(bank(train)|bank(holdout)),4)
        self.assertFalse(bank(train)&bank(holdout))
        self.assertEqual((report["count"],test["count"]),(6,6))
        inverse=graph(1,[~Rail(0)],{})
        both,_=generate(inverse)
        with self.assertRaisesRegex(ValueError,"disjoint"):
            generate(inverse,training=both)

    def test_auto_length_and_rejected_short_bursts(self):
        g=decoder(3,range(8))
        data,info=generate(g)
        self.assertEqual((info["unique_inputs"],info["count"]),(8,8))
        for x,y in read_training(g,data):
            self.assertEqual(y,1<<x)
        with self.assertRaisesRegex(ValueError,"missing output"):
            generate(g,count=7)
        for count in (0,1,False,1.5):
            with self.assertRaises(ValueError):
                generate(g,count=count)

    def test_reject_unreachable_or_incomplete(self):
        g=graph(1,[Rail(1)],{1:("sand",[Rail(0),~Rail(0)])})
        with self.assertRaisesRegex(ValueError,"missing output"):
            generate(g)
        g=adder(4)
        for raw in (b"",b"00 0\n",b"00 00\nFF 00\n",b"ff\n",b"00 xx\n",
                    b"00 00\n100 00\n",b"01 01\n02 02\n"):
            with self.assertRaises(ValueError):
                generate(g,training=raw)

    def test_graph_validation(self):
        root=adder(4)
        for key in tuple(root):
            bad=dict(root)
            del bad[key]
            with self.assertRaises(ValueError):
                generate(bad)
        for key,val in (("id",True),("level",1.0),("op","unknown"),("args",[44,0]),
                        ("invert",[True,0]),("extra",[])):
            bad=deepcopy(root)
            bad["nodes"][0][key]=val
            with self.assertRaises(ValueError):
                generate(bad)
        for bank in ("capture","launch"):
            bad=deepcopy(root)
            bad[bank][0]=bad[bank][1]
            with self.assertRaises(ValueError):
                generate(bad)
        with self.assertRaisesRegex(ValueError,"duplicate"):
            parse(b'{"nodes":[],"nodes":[]}')

    @unittest.skipUnless(shutil.which("yosys"),"Yosys required for SAT witness search")
    def test_rare_output_and_exhausted_witness(self):
        key=0x51a58f66
        g=decoder(32,[key])
        data,info=generate(g)
        self.assertEqual(info["sat_witnesses"],1)
        self.assertEqual([x for x,y in read_training(g,data) if y],[key])
        with self.assertRaisesRegex(ValueError,"no witness"):
            generate(g,training=data)

    def test_determinism_and_seed(self):
        g=adder(9)
        first=generate(g,count=11,seed=184)
        self.assertEqual(first,generate(g,count=11,seed=184))
        self.assertNotEqual(first[0],generate(g,count=11,seed=185)[0])
        self.assertEqual(first[0],generate(dict(g,name="unrelated"),count=11,seed=184)[0])
        self.assertEqual(first[1]["count"],11)

    def test_cli(self):
        with TemporaryDirectory() as temp:
            src=Path(temp)/"region.json"
            src.write_text(json.dumps(adder(4)))
            train=Path(temp)/"training.hex"
            held=Path(temp)/"holdout.hex"
            cli=[sys.executable,"-B","-m","surfing.vectors",str(src),"--out"]
            subprocess.run([*cli,train],capture_output=True,check=True)
            subprocess.run([*cli,held,"--holdout",train,"--count","9"],capture_output=True,check=True)
            for path,n in ((train,6),(held,9)):
                report=json.loads(path.with_suffix(".json").read_bytes())
                self.assertEqual(report["graph_sha256"],sha256(src.read_bytes()).hexdigest())
                self.assertEqual(report["vectors_sha256"],sha256(path.read_bytes()).hexdigest())
                self.assertEqual(len(path.read_text().splitlines()),n)
            with self.assertRaises(ValueError):
                write(src,src.with_suffix(".hex"))
            with self.assertRaises(ValueError):
                write(src,train,holdout=train)
            src.write_text(json.dumps(decoder(3,range(8))))
            out=Path(temp)/"rejected.hex"
            result=subprocess.run([*cli,out,"--count","3"],capture_output=True)
            self.assertEqual(result.returncode,1)
            self.assertFalse(out.exists() or out.with_suffix(".json").exists())


class DuplicatedLaunch(unittest.TestCase):
    @staticmethod
    def network():
        g = graph(4, [Rail(4), Rail(5)], {4: ("sxor", [Rail(0), Rail(2)]),
                                         5: ("sand", [~Rail(1), Rail(3)])})
        g["input_bits"] = [0, 0, 1, 2]
        g["launch"] = ["a", "b", "c"]
        return g

    def test_copies_share_the_same_operand(self):
        g = self.network()
        signals, _, _ = planes(g, list(range(8)))
        self.assertEqual(signals[0], signals[1])
        for word in range(8):
            a, b, c = (word >> k & 1 for k in range(3))
            self.assertEqual(evaluate(g, word)[0], (a ^ b) | ((1-a) & c) << 1)
        with self.assertRaisesRegex(ValueError, "launch width"):
            evaluate(g, 8)
        data, info = generate(g)
        self.assertEqual(info["input_bits"], 3)
        rows = read_training(g, data)
        for (a, _), (b, _), change in zip(rows, rows[1:], info["coverage"]["transitions"]):
            self.assertEqual(change["changed_inputs"], (a ^ b).bit_count())

    def test_invalid_copies(self):
        for ids in ([0, 0, 1, 1], [0, 1, 0, 2], [0, 0, 1, False], [0, 1, 2]):
            with self.subTest(ids=ids):
                with self.assertRaisesRegex(ValueError, "consecutive physical inputs"):
                    generate(dict(self.network(), input_bits=ids))

    @unittest.skipUnless(shutil.which("yosys"), "Yosys required for SAT witness search")
    def test_witness_cannot_diverge_duplicates(self):
        from .witness import solve

        g = self.network()
        self.assertEqual(solve(g, set(), [(0, 1), (1, 1)]), [6])
        with self.assertRaisesRegex(ValueError, "no witness"):
            solve(g, {4, 6}, [(1, 1)])


if __name__ == "__main__":
    unittest.main()
