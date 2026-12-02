"""Small, self-contained fixture inputs for the MCS candidate tests (no repository data, no network)."""
import os

import pandas as pd
from openpyxl import Workbook

from data_manager.mcs import dfes as D

HP_LSOA = {   # LSOA -> (domestic heat pump, hybrid) at 2024, or None for a blank-parameter all-zero row
    "L1": (100, 5), "L3": (10, 0), "L2": None, "L4": None}
PV_LSOA = {   # LSOA -> (small <=4 kW, large 4-150 kW) at 2024, kW
    "L1": (3.0, 2.0), "L2": (4.0, 1.0), "L3": (1.0, 1.0), "L4": (2.0, 1.0)}
LAD = {"L1": "E1", "L2": "E2", "L3": "", "L4": "E1"}


def dfes_workbook(path, technology, values, unit=None, years=D.YEARS, scenarios=D.SCENARIOS, extra_rows=(), sheet=None):
    spec = D.SPECS[technology]
    wb = Workbook()
    ws = wb.active
    ws.title = sheet or spec["sheet"]
    ws.append(["LSOA21CD", "LAD22CD", "Majority Licence area", "Scenario World", "Parameter", "Unit", *years])
    params = list(spec["parameters"])
    for sc in scenarios:
        for lsoa, v in values.items():
            if v is None:
                ws.append([lsoa, LAD[lsoa], "", sc, None, unit or spec["unit"], *[0 for _ in years]])
                continue
            for p, x in zip(params, v):
                ws.append([lsoa, LAD[lsoa], "", sc, p, unit or spec["unit"], *[x * (1 + 0.1 * i) for i, _ in enumerate(years)]])
    for r in extra_rows:
        ws.append(r)
    wb.save(path)
    return str(path)


def ecr_file(path, rows=None):
    cap = "Already connected Registered Capacity (MW)"
    rows = rows if rows is not None else [
        {"Reference": "R1", "Export MPAN / MSID": "1030000000001", "Energy Source 1": "Solar", "Connection Status": "Connected",
         "Date Connected": "2025-04-10", cap: "5", "Licence Area": "Eastern Power Networks (EPN)", "Postcode": "AB1 1AA", "Primary Resource Type_Group": "Solar PV"},
        {"Reference": "R2", "Export MPAN / MSID": "", "Energy Source 1": "Solar", "Connection Status": "Accepted to Connect",
         "Date Connected": "", cap: "10", "Licence Area": "Eastern Power Networks (EPN)", "Postcode": "AB1 1AA", "Primary Resource Type_Group": "Solar PV"},
        {"Reference": "R3", "Export MPAN / MSID": "", "Energy Source 1": "Wind onshore", "Connection Status": "Connected",
         "Date Connected": "2025-04-12", cap: "3", "Licence Area": "Eastern Power Networks (EPN)", "Postcode": "AB1 1AA", "Primary Resource Type_Group": "Wind"},
        {"Reference": "R4", "Export MPAN / MSID": "1030000000004", "Energy Source 1": "Solar", "Connection Status": "Connected",
         "Date Connected": "2023-06-01", cap: "2", "Licence Area": "South Eastern Power Networks (SPN)", "Postcode": "AB1 1AB", "Primary Resource Type_Group": "Solar PV"},
    ]
    pd.DataFrame(rows).to_csv(path, index=False)
    return str(path)


def lct_row(key, type_, date, rating, unit, mpan, postcode, dno="EPN", status="Connected", prop="Domestic", modified="2026-01-02"):
    return {"Key": key, "Type": type_, "Installation_Date": date, "Generation_Rating": rating, "Unit": unit, "MPAN": mpan,
            "MPAN_Postcode": postcode, "DNO": dno, "Status": status, "Property_Type": prop, "DW_ModifiedDate": modified}


def lct_file(path, rows):
    pd.DataFrame(rows).to_csv(path, index=False)
    return str(path)
