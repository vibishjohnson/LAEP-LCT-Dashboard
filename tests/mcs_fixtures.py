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


# Real header lists (read from lct/LCT Register.csv and lct/lct_register_latest.csv on 2026-12-02; no data copied)
PASCAL_HEADER = ["Key", "MPAN", "MPAN_Address", "MPAN_Postcode", "MPAN_Easting", "MPAN_Northing", "Type", "Category", "Generation_Rating",
                 "Import_Rating", "Export_Rating", "Unit", "Installation_Date", "DNO", "No_Phases", "LV_Feeder_Way", "Substation_Name",
                 "Substation_Alias", "Transformer_Ref", "MPAN_Count", "Equipment", "SiteName", "SiteNumber", "ONANRating", "EquipmentClassDesc",
                 "TX_No_Phases", "Site_Easting", "Site_Northing", "Status", "Assumed_Rating", "DW_CreatedDate", "DW_ModifiedDate", "Property_Type",
                 "Area", "Transaction_Type", "Initiate_Request", "Feeder", "Primary", "Commissioning_Date", "EquipmentClass", "Service_Request",
                 "General_Enquiry", "Quote_Number", "Sales_Order"]
DATABRICKS_HEADER = ["lct_register_key", "mpan", "mpan_address", "mpan_postcode", "mpan_easting", "mpan_northing", "type", "category",
                     "generation_rating", "import_rating", "export_rating", "agreed_limited_export", "assumed_rating", "onan_rating", "unit",
                     "installation_date", "commissioning_date", "no_phases", "tx_no_phases", "lv_feeder_way", "dno", "substation_name",
                     "substation_alias", "transformer_ref", "mpan_count", "equipment_number", "equipment_class", "equipment_class_desc",
                     "site_name", "site_number", "site_easting", "site_northing", "transaction_type", "status", "property_type", "area",
                     "initiate_request", "feeder", "primary", "service_request", "general_enquiry", "quote_number", "sales_order", "source",
                     "lct_created_date", "lct_modified_date", "adls_last_merged"]


def lct_file_full(path, rows, fmt="PASCAL", source="SAP_CRM"):
    """Register file with the complete real header of either format. rows: PascalCase dicts (as lct_row); a row may carry
    "_source" (Databricks `source`, default `source`). Databricks dates are written as the extract writes them."""
    from data_manager import lct_register as LR
    out = []
    for r in rows:
        r = dict(r)
        src = r.pop("_source", source)
        if fmt == "PASCAL":
            out.append({c: r.get(c, "") for c in PASCAL_HEADER})
            continue
        d = {c: "" for c in DATABRICKS_HEADER}
        for canon, v in r.items():
            d[LR.MAPPING[canon]] = v
        d["source"] = src
        d["adls_last_merged"] = d["lct_modified_date"]
        out.append(d)
    pd.DataFrame(out, columns=PASCAL_HEADER if fmt == "PASCAL" else DATABRICKS_HEADER).to_csv(path, index=False)
    return str(path)
