# CVR discovery — 2026-12-08

**UTC:** 2026-12-08T04:29:55Z  
**SEC ok:** True  
**SEC added:** 25  
**CSV/inbox / free-news added:** 25  
**Stubs created:** 25  
**Unhealthy streak:** False  

Context-tier candidates / stubs stay off the **CVRs** filter until `cvr_terms.json` has `stub=false` and `terms_complete=true` with max payout or milestones.

Free auto feeds: SEC EFTS, Google News RSS, SEC Atom (no API keys).

## Stub folders created

- `IBRX/` (+ skeleton terms / evidence / manifest)
- `HHS/` (+ skeleton terms / evidence / manifest)
- `MVNC/` (+ skeleton terms / evidence / manifest)
- `LINK/` (+ skeleton terms / evidence / manifest)
- `HSY/` (+ skeleton terms / evidence / manifest)
- `ATEK/` (+ skeleton terms / evidence / manifest)
- `NSIT/` (+ skeleton terms / evidence / manifest)
- `PECE/` (+ skeleton terms / evidence / manifest)
- `ZETA/` (+ skeleton terms / evidence / manifest)
- `USNA/` (+ skeleton terms / evidence / manifest)
- `NCNO/` (+ skeleton terms / evidence / manifest)
- `MRVL/` (+ skeleton terms / evidence / manifest)
- `GWRE/` (+ skeleton terms / evidence / manifest)
- `PTHS/` (+ skeleton terms / evidence / manifest)
- `BF-A/` (+ skeleton terms / evidence / manifest)
- `CRMT/` (+ skeleton terms / evidence / manifest)
- `IDT/` (+ skeleton terms / evidence / manifest)
- `SLNH/` (+ skeleton terms / evidence / manifest)
- `TTAN/` (+ skeleton terms / evidence / manifest)
- `NXXT/` (+ skeleton terms / evidence / manifest)
- `RILY/` (+ skeleton terms / evidence / manifest)
- `APG/` (+ skeleton terms / evidence / manifest)
- `DAN/` (+ skeleton terms / evidence / manifest)
- `INSM/` (+ skeleton terms / evidence / manifest)
- `WEX/` (+ skeleton terms / evidence / manifest)

## New candidates

| Ticker | Source | Form | CIK | Hint |
|--------|--------|------|-----|------|
| `IBRX` | sec_full_text | 8-K | 0001326110 | https://www.sec.gov/Archives/edgar/data/1326110/000119312526483057/ |
| `HHS` | sec_full_text | 8-K | 0000045919 | https://www.sec.gov/Archives/edgar/data/45919/000162828026077017/ |
| `MVNC` | sec_full_text | 8-K | 0001439264 | https://www.sec.gov/Archives/edgar/data/1439264/000168316826009227/ |
| `LINK` | sec_full_text | 8-K | 0000828146 | https://www.sec.gov/Archives/edgar/data/828146/000110465926134303/ |
| `HSY` | sec_full_text | 8-K | 0000047111 | https://www.sec.gov/Archives/edgar/data/47111/000162828026076897/ |
| `ATEK` | sec_full_text | 8-K | 0001882198 | https://www.sec.gov/Archives/edgar/data/1882198/000175392626002347/ |
| `NSIT` | sec_full_text | 8-K | 0000932696 | https://www.sec.gov/Archives/edgar/data/932696/000093269626000093/ |
| `PECE` | sec_full_text | 8-K | 0002088626 | https://www.sec.gov/Archives/edgar/data/2088626/000149315226055344/ |
| `ZETA` | sec_full_text | 8-K | 0001851003 | https://www.sec.gov/Archives/edgar/data/1851003/000119312526485185/ |
| `USNA` | sec_full_text | 8-K | 0000896264 | https://www.sec.gov/Archives/edgar/data/896264/000089626426000080/ |
| `NCNO` | sec_full_text | 8-K | 0001902733 | https://www.sec.gov/Archives/edgar/data/1902733/000190273326000126/ |
| `MRVL` | sec_full_text | 8-K | 0001835632 | https://www.sec.gov/Archives/edgar/data/1835632/000110465926133339/ |
| `GWRE` | sec_full_text | 8-K | 0001528396 | https://www.sec.gov/Archives/edgar/data/1528396/000152839626000080/ |
| `PTHS` | sec_full_text | S-4 | 0001919246 | https://www.sec.gov/Archives/edgar/data/1919246/000110465926134802/ |
| `BF-A` | sec_full_text | 8-K | 0000014693 | https://www.sec.gov/Archives/edgar/data/14693/000001469326000055/ |
| `CRMT` | sec_full_text | 8-K | 0000799850 | https://www.sec.gov/Archives/edgar/data/799850/000117184326007728/ |
| `IDT` | sec_full_text | 8-K | 0001005731 | https://www.sec.gov/Archives/edgar/data/1005731/000143774926038838/ |
| `SLNH` | sec_full_text | 8-K | 0000064463 | https://www.sec.gov/Archives/edgar/data/64463/000149315226055637/ |
| `TTAN` | sec_full_text | 8-K | 0001638826 | https://www.sec.gov/Archives/edgar/data/1638826/000163882626000122/ |
| `NXXT` | sec_full_text | 8-K | 0001817004 | https://www.sec.gov/Archives/edgar/data/1817004/000149315226055068/ |
| `RILY` | sec_full_text | S-4 | 0001464790 | https://www.sec.gov/Archives/edgar/data/1464790/000121390026127269/ |
| `APG` | sec_full_text | 8-K | 0001796209 | https://www.sec.gov/Archives/edgar/data/1796209/000119312526480932/ |
| `DAN` | sec_full_text | 8-K | 0000026780 | https://www.sec.gov/Archives/edgar/data/26780/000119312526482014/ |
| `INSM` | sec_full_text | 8-K | 0001104506 | https://www.sec.gov/Archives/edgar/data/1104506/000114036126045364/ |
| `WEX` | sec_full_text | 8-K | 0001309108 | https://www.sec.gov/Archives/edgar/data/1309108/000114036126045592/ |

## Next actions

1. Confirm target vs acquirer (CIK resolve already preferred target).
2. Pull merger exhibit / CVR agreement into ticker `investor-documents/sec/`.
3. Complete `cvr_terms.json` (`stub=false`, `terms_complete=true`).
4. Nightly sync will sleeve + surface on dashboard.

