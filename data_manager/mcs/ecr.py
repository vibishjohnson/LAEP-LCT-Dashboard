"""
Utility-scale solar from the Embedded Capacity Register (ECR >= 1 MW), kept apart from small-scale installation flows.

  lct/ecr_large.csv   sites with registered capacity >= 1 MW; solar = Energy Source 1 "Solar" or resource group "Solar PV"
  Only "Connected" sites with a Date Connected are generation; "Accepted to Connect" is pipeline and is never a flow.
LCT Register solar records rated >= 1 MW are matched to ECR (export MPAN, else postcode) and never enter the
small-scale MCS / LCT flows.
"""
import os

import pandas as pd

from . import contract as K

CAP = "Already connected Registered Capacity (MW)"
DNO = {"Eastern Power Networks (EPN)": "EPN", "South Eastern Power Networks (SPN)": "SPN", "London Power Networks (LPN)": "LPN"}


class ECRError(ValueError):
    pass


def load(path, geo):
    if not os.path.exists(path):
        return {"path": path, "exists": False}, pd.DataFrame()
    e = pd.read_csv(path, low_memory=False, encoding_errors="replace", dtype=str, keep_default_na=False)
    e.columns = [c.strip() for c in e.columns]
    need = ["Energy Source 1", "Connection Status", "Date Connected", CAP, "Licence Area", "Postcode"]
    miss = [c for c in need if c not in e.columns]
    if miss:
        raise ECRError(f"ECR file is missing columns {miss}")
    solar = e[(e["Energy Source 1"].str.strip() == "Solar") | (e.get("Primary Resource Type_Group", "") == "Solar PV")]
    mw = pd.to_numeric(solar[CAP], errors="coerce")
    d = solar["Date Connected"].map(lambda x: K.parse_date(x)[0] or "")
    loc = [geo.locate(p) for p in solar.Postcode]
    out = pd.DataFrame({"reference": solar.get("Reference", pd.Series("", index=solar.index)).values,
                        "export_mpan": [K.mpan_status(m)[0] or "" for m in solar.get("Export MPAN / MSID", pd.Series("", index=solar.index))],
                        "postcode": [l[1] or "" for l in loc], "status": solar["Connection Status"].str.strip().values,
                        "date_connected": d.values, "period": d.str[:7].values, "mw": mw.values,
                        "dno": solar["Licence Area"].map(DNO).fillna("").values, "located_dno": [l[3] for l in loc],
                        "lad22cd": [l[4] for l in loc], "laep": [l[5] for l in loc], "scope_status": [l[0] for l in loc]})
    if (out.mw.dropna() < 1).any():
        raise ECRError(f"ECR large file has {int((out.mw < 1).sum())} solar sites below 1 MW (wrong file or units)")
    conn = out[out.status == "Connected"]
    info = {"path": path, "exists": True, "solar_sites": len(out), "connected": len(conn), "connected_mw": round(float(conn.mw.sum()), 3),
            "accepted_to_connect_pipeline": int((out.status != "Connected").sum()),
            "connected_without_date": int((conn.date_connected == "").sum()),
            "licence_vs_postcode_dno_disagree": int(((conn.located_dno != "") & (conn.located_dno != conn.dno)).sum())}
    return info, out


def monthly(ecr, months):
    c = ecr[(ecr.status == "Connected") & ecr.period.isin(months)]
    return c.groupby(["period", "dno", "lad22cd", "laep"], dropna=False).agg(sites=("mw", "size"), mw=("mw", "sum")).reset_index()


def match_lct(lct_utility, ecr):
    """LCT Register solar >= 1 MW against ECR connected sites: by export MPAN, else by postcode."""
    c = ecr[ecr.status == "Connected"]
    by_mpan, by_pc = set(c.export_mpan) - {""}, set(c.postcode) - {""}
    st = ["ECR_MPAN" if m and m in by_mpan else ("ECR_POSTCODE" if p and p in by_pc else "NOT_IN_ECR")
          for m, p in zip(lct_utility.mpan, lct_utility.postcode)]
    return lct_utility.assign(ecr_match=st)
