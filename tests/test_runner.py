import sys
import unittest
from pathlib import Path
from unittest.mock import patch
import json
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"src"))
import runner

class FirewallTests(unittest.TestCase):
    def test_firewall_defaults_and_rule_order(self):
        rules=[]
        def fake_cmd(*args):
            if args[:4]==("ip","-j","route","show"):
                return json.dumps([{"dev":"eth0","gateway":"172.23.0.1"}])
            if args[:4]==("ip","-j","-4","route"):
                return json.dumps([{"dst":"172.23.0.0/16","dev":"eth0"}])
            raise AssertionError(args)
        with patch.object(runner,"cmd",fake_cmd),patch.object(runner,"ipt",side_effect=lambda *x:rules.append(x)),patch.object(runner,"hook",side_effect=lambda *x:rules.append(x)),patch.object(runner,"ALLOW",["192.168.10.20/32"]),patch.object(runner,"DENY",["192.168.10.1/32"]):
            runner.firewall()
        out=[r for r in rules if r[:2]==("-A","FB-OUT")]
        self.assertIn(("-A","FB-OUT","-d","169.254.0.0/16","-j","DROP"),out)
        self.assertIn(("-A","FB-OUT","-d","172.23.0.0/16","-j","DROP"),out)
        denied=out.index(("-A","FB-OUT","-d","192.168.10.1/32","-j","DROP"))
        dispatch=out.index(("-A","FB-OUT","-j","FB-POLICIES"))
        self.assertLess(denied,dispatch)
        self.assertFalse(any(r[-1]=="ACCEPT" for r in out))
        self.assertEqual(out[-1],("-A","FB-OUT","-j","DROP"))
        self.assertEqual([r for r in rules if r[:2]==("-A","FB-SOURCES")][-1],("-A","FB-SOURCES","-j","DROP"))
    def test_per_vm_policies(self):
        from types import SimpleNamespace
        from models import UserConfig
        rules=[]
        restricted=UserConfig.model_validate({"network_policy":{"allow_internet":False,"allow_dns":False,
            "allowed_destinations":[{"cidr":"192.168.10.20/32","ports":[8080]}]}})
        a=SimpleNamespace(slot=0,tap="fc0",ip="100.64.0.2",config=restricted)
        b=SimpleNamespace(slot=1,tap="fc1",ip="100.64.0.6",config=UserConfig())
        with patch.object(runner,"ipt",side_effect=lambda *x:rules.append(x)):
            runner.install_policy(a);runner.install_policy(b)
        pa=[r for r in rules if r[:2]==("-A","FB-P0")]
        pb=[r for r in rules if r[:2]==("-A","FB-P1")]
        allows=[r for r in pa if r[-1]=="ACCEPT"]
        self.assertEqual(len(allows),1)
        self.assertIn("192.168.10.20/32",allows[0]);self.assertIn("8080",allows[0])
        self.assertLess(pa.index(allows[0]),pa.index(("-A","FB-P0","-d","192.168.0.0/16","-j","DROP")))
        self.assertEqual(pa[-1],("-A","FB-P0","-j","DROP"))
        self.assertTrue(any("53" in r and r[-1]=="ACCEPT" for r in pb))
        self.assertFalse(any("192.168.10.20/32" in r for r in pb))
        for vm in (a,b):
            dispatch=rules.index(("-I","FB-POLICIES","1","-i",vm.tap,"-j",runner.policy_chain(vm.slot)))
            source=rules.index(("-I","FB-SOURCES","1","-i",vm.tap,"-s",vm.ip+"/32","-j","RETURN"))
            self.assertLess(dispatch,source)
    def test_host_resource_ceiling(self):
        from models import UserConfig
        from fastapi import HTTPException
        with patch.object(runner,"MAX_MEMORY",1536):
            with self.assertRaises(HTTPException):
                runner.validate_config(UserConfig(resources={"memory_mib":2048}))
    def test_dns_deny(self):
        def fake_cmd(*args):
            return json.dumps([{"dev":"eth0","gateway":"172.23.0.1"}]) if args[2]=="route" else json.dumps([{"dst":"172.23.0.0/16"}])
        with patch.object(runner,"cmd",fake_cmd),patch.object(runner,"DNS","169.254.169.254"):
            with self.assertRaises(RuntimeError):
                runner.firewall()

if __name__=="__main__": unittest.main()
