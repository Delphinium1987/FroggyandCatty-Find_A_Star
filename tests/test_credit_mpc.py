import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import credit
import credit_mpc as mpc
import store


TABLE = """<pre>
Number (&amp; Name)              Prov.       Discovery                     Name   Discoverer(s)
                             Des.        Date        Site              Ref.
 (21390) <a href="unused">Shindo</a>              1998 FV28   1998 03 20  Socorro            53313 LINEAR
</pre>"""
OBS = "21390J98F28V* C1998 03 20.12952 11 21 45.60 +07 32 23.0          17.4  aa0739704"


class OfficialDiscoveryTests(unittest.TestCase):
    def test_named_object_and_exact_catalog_row(self):
        case = {"status":"known_match","verification":{"status":"known_match","matched_object":"(21390) Shindo"}}
        self.assertEqual(mpc.number_for(case),"21390")
        self.assertIsNone(mpc.number_for(dict(case,status="unmatched")))
        self.assertIsNone(mpc.number_for(dict(case,matched_object="(22222) Another")))
        self.assertIsNone(mpc.number_for({"status":"known_match","matched_object":"1998 FV28"}))
        self.assertIsNone(mpc._discovery(TABLE,"2139"))
        row=mpc._discovery(TABLE,"21390")
        self.assertEqual((row["name"],row["location"],row["discovery_date"]),("LINEAR","Socorro","1998-03-20"))
        with self.assertRaises(ValueError):
            mpc._discovery("<pre>unexpected fields</pre>","21390")

    def test_station_requires_a_unique_dated_discovery_marker(self):
        both="\n".join([OBS,OBS[:-3]+"F51"])
        with patch.object(mpc,"_read",return_value=json.dumps([{"OBS80":both}])):
            self.assertEqual(mpc._discovery_station("21390","1998-03-20"),(None,None))

    def test_mpc_date_asterisk_refers_to_credit_rule(self):
        row="(301827)                     2011 QY1    2004 01 16* Kitt Peak                Spacewatch"
        heading=TABLE.split(" (21390)")[0]
        page=heading+row+"\n</pre>"
        note='<p>If there is an asterisk after the discovery date, see\n<a href="/mpec/K10/K10U20.html"><i>MPEC</i> 2010-U20</a>.</p>'
        result=mpc._discovery(page+note,"301827")
        self.assertEqual(result["discovery_date"],"2004-01-16")
        self.assertEqual(result["name"],"Spacewatch")
        self.assertEqual(result["official_row"],row)
        self.assertEqual(result["discovery_rule"],"MPEC 2010-U20")
        self.assertEqual(result["discovery_date_marker"],"*")
        with self.assertRaises(ValueError):
            mpc._discovery(page,"301827")
        with self.assertRaises(ValueError):
            mpc._discovery(page.replace("16*","16?")+note,"301827")

    def test_cache_revision_reuse_and_failed_refresh(self):
        def provider(url,body=None,**kwargs):
            return TABLE if url.startswith(mpc.LISTS) else json.dumps([{"OBS80":OBS}])
        with TemporaryDirectory() as tmp,patch.object(store,"DATA",Path(tmp)),patch.object(mpc,"_volumes",{}):
            with patch.object(mpc,"_read",side_effect=provider) as fetch:
                first=mpc.lookup(21390)
                item={"status":"known_match","epochs":[]}
                official=credit.validate(first["records"],item)["events"][0]
                self.assertIsNone(official["publication_date"])
                self.assertEqual(official["date_basis"],"discovery_observation")
                self.assertEqual(official["obs_code"],"704")
                self.assertEqual(official["party"],"external")
                self.assertEqual(official["name"],"LINEAR")
                self.assertEqual(mpc.lookup(21390),first)
                self.assertEqual(mpc.lookup(21391)["status"],"unknown")
                self.assertEqual(fetch.call_count,2)
            marker=store.read_json(Path(tmp)/"credit-sources/.revision")
            with patch.object(mpc,"_volume",side_effect=TimeoutError("MPC timeout")):
                failed=mpc.lookup(21390,refresh=True)
            self.assertEqual(failed["status"],"query_error")
            self.assertEqual(failed["last_success"],first)
            self.assertNotEqual(store.read_json(Path(tmp)/"credit-sources/.revision"),marker)
            manual={"events":[{"kind":"submitted","name":"Submitter","party":"external"}]}
            self.assertEqual(mpc.merge(manual,failed)["events"],manual["events"]+first["records"]["events"])
            self.assertEqual(len(manual["events"]),1)
