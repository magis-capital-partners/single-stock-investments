# CVR discovery — 2026-12-01

**UTC:** 2026-12-01T05:56:51Z  
**SEC ok:** True  
**SEC added:** 25  
**CSV/inbox / free-news added:** 25  
**Stubs created:** 25  
**Unhealthy streak:** False  

Context-tier candidates / stubs stay off the **CVRs** filter until `cvr_terms.json` has `stub=false` and `terms_complete=true` with max payout or milestones.

Free auto feeds: SEC EFTS, Google News RSS, SEC Atom (no API keys).

## Stub folders created

- `BCPC/` (+ skeleton terms / evidence / manifest)
- `ELMT/` (+ skeleton terms / evidence / manifest)
- `CENT/` (+ skeleton terms / evidence / manifest)
- `GHM/` (+ skeleton terms / evidence / manifest)
- `DMII/` (+ skeleton terms / evidence / manifest)
- `MMS/` (+ skeleton terms / evidence / manifest)
- `ONEW/` (+ skeleton terms / evidence / manifest)
- `VIVK/` (+ skeleton terms / evidence / manifest)
- `AIRE/` (+ skeleton terms / evidence / manifest)
- `SPH/` (+ skeleton terms / evidence / manifest)
- `CMP/` (+ skeleton terms / evidence / manifest)
- `EMBC/` (+ skeleton terms / evidence / manifest)
- `PANW/` (+ skeleton terms / evidence / manifest)
- `NUTX/` (+ skeleton terms / evidence / manifest)
- `IIIV/` (+ skeleton terms / evidence / manifest)
- `GEOS/` (+ skeleton terms / evidence / manifest)
- `MDT/` (+ skeleton terms / evidence / manifest)
- `MFP/` (+ skeleton terms / evidence / manifest)
- `KITT/` (+ skeleton terms / evidence / manifest)
- `MOG-A/` (+ skeleton terms / evidence / manifest)
- `IESC/` (+ skeleton terms / evidence / manifest)
- `CODX/` (+ skeleton terms / evidence / manifest)
- `CLSK/` (+ skeleton terms / evidence / manifest)
- `MTZ/` (+ skeleton terms / evidence / manifest)
- `CNTM/` (+ skeleton terms / evidence / manifest)

## New candidates

| Ticker | Source | Form | CIK | Hint |
|--------|--------|------|-----|------|
| `BCPC` | sec_full_text | 8-K | 0000009326 | https://www.sec.gov/Archives/edgar/data/9326/000114036126046095/ |
| `ELMT` | sec_full_text | 8-K | 0002101698 | https://www.sec.gov/Archives/edgar/data/2101698/000121390026123746/ |
| `CENT` | sec_full_text | 8-K | 0000887733 | https://www.sec.gov/Archives/edgar/data/887733/000088773326000024/ |
| `GHM` | sec_full_text | 8-K | 0000716314 | https://www.sec.gov/Archives/edgar/data/716314/000119312526471087/ |
| `DMII` | sec_full_text | 8-K | 0002040475 | https://www.sec.gov/Archives/edgar/data/2040475/000147793226007137/ |
| `MMS` | sec_full_text | 8-K | 0001032220 | https://www.sec.gov/Archives/edgar/data/1032220/000103222026000052/ |
| `ONEW` | sec_full_text | 8-K | 0001772921 | https://www.sec.gov/Archives/edgar/data/1772921/000177292126000057/ |
| `VIVK` | sec_full_text | 8-K | 0001450704 | https://www.sec.gov/Archives/edgar/data/1450704/000182912626012880/ |
| `AIRE` | sec_full_text | 8-K | 0001859199 | https://www.sec.gov/Archives/edgar/data/1859199/000121390026121461/ |
| `SPH` | sec_full_text | 8-K/A | 0001005210 | https://www.sec.gov/Archives/edgar/data/1005210/000119312526477186/ |
| `CMP` | sec_full_text | 8-K | 0001227654 | https://www.sec.gov/Archives/edgar/data/1227654/000122765426000095/ |
| `EMBC` | sec_full_text | 8-K | 0001872789 | https://www.sec.gov/Archives/edgar/data/1872789/000187278926000037/ |
| `PANW` | sec_full_text | 8-K | 0001327567 | https://www.sec.gov/Archives/edgar/data/1327567/000132756726000030/ |
| `NUTX` | sec_full_text | 8-K | 0001479681 | https://www.sec.gov/Archives/edgar/data/1479681/000162828026074363/ |
| `IIIV` | sec_full_text | 8-K | 0001728688 | https://www.sec.gov/Archives/edgar/data/1728688/000172868826000051/ |
| `GEOS` | sec_full_text | 8-K | 0001001115 | https://www.sec.gov/Archives/edgar/data/1001115/000143774926037760/ |
| `MDT` | sec_full_text | 8-K | 0001613103 | https://www.sec.gov/Archives/edgar/data/1613103/000162828026075604/ |
| `MFP` | sec_full_text | 8-K | 0002088281 | https://www.sec.gov/Archives/edgar/data/2088281/000119312526464750/ |
| `KITT` | sec_full_text | 8-K | 0001849820 | https://www.sec.gov/Archives/edgar/data/1849820/000184982026000177/ |
| `MOG-A` | sec_full_text | 8-K | 0000067887 | https://www.sec.gov/Archives/edgar/data/67887/000162828026075170/ |
| `IESC` | sec_full_text | 8-K | 0001048268 | https://www.sec.gov/Archives/edgar/data/1048268/000104826826000176/ |
| `CODX` | sec_full_text | 8-K | 0001692415 | https://www.sec.gov/Archives/edgar/data/1692415/000149315226053511/ |
| `CLSK` | sec_full_text | 8-K | 0000827876 | https://www.sec.gov/Archives/edgar/data/827876/000119312526475677/ |
| `MTZ` | sec_full_text | 8-K | 0000015615 | https://www.sec.gov/Archives/edgar/data/15615/000119312526470279/ |
| `CNTM` | sec_full_text | 8-K | 0001895249 | https://www.sec.gov/Archives/edgar/data/1895249/000110465926128862/ |

## Next actions

1. Confirm target vs acquirer (CIK resolve already preferred target).
2. Pull merger exhibit / CVR agreement into ticker `investor-documents/sec/`.
3. Complete `cvr_terms.json` (`stub=false`, `terms_complete=true`).
4. Nightly sync will sleeve + surface on dashboard.

