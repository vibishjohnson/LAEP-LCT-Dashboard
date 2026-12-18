# LCT tracker dashboard

This site publishes the UK Power Networks **Low Carbon Technology (LCT) tracker dashboard**. It shows how quickly low carbon
technologies are being taken up in the UK Power Networks areas (Eastern, London and South Eastern Power Networks) and compares that
uptake with our forecasts.

**Live dashboard:** https://ukpn-dso.github.io/LCT-tracker-dashboard/

## What the dashboard shows

For each technology, the dashboard compares what has actually been installed or registered with what was forecast. You can view the
whole network, a licence area, a local authority or a Local Area Energy Plan (LAEP) area.

Technologies:

- **Electric vehicles** (battery-electric and plug-in hybrid)
- **Heat pumps**
- **Solar PV** (installations of 4 kW or less)
- **EV chargers** (home chargers, plus public charging devices)

Forecasts:

- **DFES 2026**: UK Power Networks Distribution Future Energy Scenarios, Holistic Transition scenario
- **Holistic Transition with LAEP inputs** and **Holistic Transition without LAEP inputs**, so you can see what the local plans changed
- **ED3 sensitivity**: the sensitivity submitted in UK Power Networks' ED3 business plan

## Data sources

- Department for Transport (DfT) vehicle licensing statistics (electric vehicles)
- Society of Motor Manufacturers and Traders (SMMT) new-vehicle registrations, used for monthly estimates between the quarterly DfT
  releases. These estimates are provisional, not final figures.
- Microgeneration Certification Scheme (MCS) installation records (heat pumps and solar PV)
- UK Power Networks connection notifications (heat pumps, solar PV and home EV chargers)
- ZapMap (public charging devices)

Recent months are provisional and may change when later data arrive.

## Updates

The dashboard is updated **monthly**.

- `index.html` is always the latest version.
- `archive/` keeps a copy of each monthly version, named `LCT_Dashboard_<date>.html`.
- `CHANGELOG.md` lists each update and how recent its data are.

Each page is self-contained. It includes all its data and works offline once downloaded.

## Contact

UK Power Networks DSO
