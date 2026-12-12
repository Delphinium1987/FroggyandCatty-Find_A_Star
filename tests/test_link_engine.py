import unittest

import orbit_fit as orbit
import link_engine
import numpy as np
from astropy.time import Time
from scipy.integrate import solve_ivp


class OrbitLinkTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Independent numerical dynamics integration, no production prediction/propagation.
        cls.start = 2456800.6
        (ref,), (earth,), (vel,) = orbit.station_state([cls.start],"500")
        cls.ref = ref
        r = earth*2.6 + np.array([0.,0.,.03])
        v = orbit.unit(vel)*np.sqrt(orbit.MU/np.linalg.norm(r)) + [.0002,0,.0003]
        cls.state = np.r_[r,v]
        def acceleration(t,state):
            return np.r_[state[3:], -orbit.MU*state[:3]/np.linalg.norm(state[:3])**3]
        origin = solve_ivp(acceleration, (0,-1), cls.state, method="DOP853", atol=1e-14,rtol=1e-13)
        cls.integration = solve_ivp(acceleration,(-1,32),origin.y[:,-1],method="DOP853",
                                    dense_output=True,atol=1e-14,rtol=1e-13)

    def detection(self, day, code, label, source):
        jd = self.start+day
        (t,), (obs,), _ = orbit.station_state([jd],code)
        dt = t-self.ref
        ray = self.integration.sol(dt)[:3]-obs
        for _ in range(4):
            ray = self.integration.sol(dt-np.linalg.norm(ray)/orbit.LIGHT_SPEED)[:3]-obs
        vec = orbit.unit(ray)
        return dict(det_id=f"{label}-{day}", source=source, obs_code=code, jd_utc=jd,
                    night=Time(jd,format="jd").iso[:10], tracklet_id=label if source=="itf" else None,
                    ra_deg=np.degrees(np.arctan2(vec[1],vec[0]))%360,
                    dec_deg=np.degrees(np.arcsin(vec[2])), known_status="unchecked", mag=20.,band="r")

    def test_circular_and_numerical_propagation(self):
        days = np.array([0.,.5,4.,29.,-.8])
        calculated = orbit.propagate(self.state,days)
        np.testing.assert_allclose(calculated,self.integration.sol(days).T,atol=1e-10,rtol=0)
        circular = [1,0,0,0,np.sqrt(orbit.MU),0]
        period = 2*np.pi/np.sqrt(orbit.MU)
        np.testing.assert_allclose(orbit.propagate(circular,[period/4])[0], [0,1,0,-np.sqrt(orbit.MU),0,0],atol=1e-10)

    def test_cross_survey_two_tracklets_singleton_and_held_out_prediction(self):
        first = [self.detection(.01+i*.017,"F51","A","itf") for i in range(3)]
        second = [self.detection(6.25+i*.02,"I41","B","ps1") for i in range(2)]
        third = self.detection(12.14,"F51","C","ps1")
        known = dict(third,det_id="known",known_status="known")
        duplicate = dict(first[0],det_id="ps1-duplicate",source="ps1",tracklet_id=None)
        seeds = list(link_engine.search(first+second+[duplicate,known],"main-belt"))
        self.assertEqual(len(seeds),1)
        self.assertEqual(len(seeds[0]["epochs"]),5)
        extended = link_engine.precover(seeds[0],[third])
        self.assertEqual(extended["precovered"],[third["det_id"]])
        self.assertLess(extended["rms"],.02)
        outside = self.detection(20.1,"G96","D","ps1")
        predicted = orbit.predict(extended["orbit"],outside["jd_utc"],"G96")
        self.assertLess(np.linalg.norm(orbit.direction(*predicted)-orbit.direction(
            outside["ra_deg"],outside["dec_deg"]))*orbit.ARCSEC,.1)
        bad = [dict(r,ra_deg=(r["ra_deg"]+1)%360) for r in second]
        self.assertEqual(list(link_engine.search(first+bad,"main-belt")),[])

    def test_observatories_and_unsupported_code(self):
        t, x, _ = orbit.station_state([self.start],"W84")
        _, y, _ = orbit.station_state([self.start],"F51")
        self.assertGreater(np.linalg.norm(x-y),1e-5)
        with self.assertRaises(ValueError):
            orbit.station_state([self.start],"XYZ")

    def test_one_night_callbacks_keep_catalog_singletons(self):
        unrelated = self.detection(1,"F51","single","ps1")
        pair = [self.detection(.01,"F51","obj1","ps1"),self.detection(.03,"F51","obj2","ps1")]
        saved = []
        self.assertEqual(list(link_engine.search(pair+[unrelated],on_tracklets=saved.extend)),[])
        self.assertEqual(saved,[tuple(p["det_id"] for p in pair)])
