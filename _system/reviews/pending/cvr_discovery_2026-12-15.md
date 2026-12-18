# CVR discovery — 2026-12-15

**UTC:** 2026-12-15T12:12:42Z  
**SEC ok:** True  
**SEC added:** 21  
**CSV/inbox / free-news added:** 21  
**Stubs created:** 21  
**Unhealthy streak:** False  

Context-tier candidates / stubs stay off the **CVRs** filter until `cvr_terms.json` has `stub=false` and `terms_complete=true` with max payout or milestones.

Free auto feeds: SEC EFTS, Google News RSS, SEC Atom (no API keys).

## Stub folders created

- `ARTV/` (+ skeleton terms / evidence / manifest)
- `VEEA/` (+ skeleton terms / evidence / manifest)
- `RYTM/` (+ skeleton terms / evidence / manifest)
- `SPWH/` (+ skeleton terms / evidence / manifest)
- `CYH/` (+ skeleton terms / evidence / manifest)
- `ATLC/` (+ skeleton terms / evidence / manifest)
- `OSS/` (+ skeleton terms / evidence / manifest)
- `HII/` (+ skeleton terms / evidence / manifest)
- `LIVE/` (+ skeleton terms / evidence / manifest)
- `YEXT/` (+ skeleton terms / evidence / manifest)
- `STE/` (+ skeleton terms / evidence / manifest)
- `TOPP/` (+ skeleton terms / evidence / manifest)
- `SWIM/` (+ skeleton terms / evidence / manifest)
- `INSG/` (+ skeleton terms / evidence / manifest)
- `MTN/` (+ skeleton terms / evidence / manifest)
- `LTGO/` (+ skeleton terms / evidence / manifest)
- `CLFD/` (+ skeleton terms / evidence / manifest)
- `SNPS/` (+ skeleton terms / evidence / manifest)
- `GRML/` (+ skeleton terms / evidence / manifest)
- `STWI/` (+ skeleton terms / evidence / manifest)
- `SUNB/` (+ skeleton terms / evidence / manifest)

## New candidates

| Ticker | Source | Form | CIK | Hint |
|--------|--------|------|-----|------|
| `ARTV` | sec_full_text | 8-K | 0001817241 | https://www.sec.gov/Archives/edgar/data/1817241/000119312526493831/ |
| `VEEA` | sec_full_text | 8-K | 0001840317 | https://www.sec.gov/Archives/edgar/data/1840317/000121390026127742/ |
| `RYTM` | sec_full_text | 8-K | 0001649904 | https://www.sec.gov/Archives/edgar/data/1649904/000110465926137100/ |
| `SPWH` | sec_full_text | 8-K | 0001132105 | https://www.sec.gov/Archives/edgar/data/1132105/000119312526496229/ |
| `CYH` | sec_full_text | 8-K | 0001108109 | https://www.sec.gov/Archives/edgar/data/1108109/000119312526496043/ |
| `ATLC` | sec_full_text | 8-K | 0001464343 | https://www.sec.gov/Archives/edgar/data/1464343/000143774926039567/ |
| `OSS` | sec_full_text | 8-K | 0001394056 | https://www.sec.gov/Archives/edgar/data/1394056/000119312526495266/ |
| `HII` | sec_full_text | 8-K | 0001501585 | https://www.sec.gov/Archives/edgar/data/1501585/000150158526000063/ |
| `LIVE` | sec_full_text | 8-K | 0001045742 | https://www.sec.gov/Archives/edgar/data/1045742/000143774926039322/ |
| `YEXT` | sec_full_text | 8-K | 0001614178 | https://www.sec.gov/Archives/edgar/data/1614178/000162828026077810/ |
| `STE` | sec_full_text | 8-K | 0001757898 | https://www.sec.gov/Archives/edgar/data/1757898/000119312526492126/ |
| `TOPP` | sec_full_text | 8-K | 0001960847 | https://www.sec.gov/Archives/edgar/data/1960847/000121390026128077/ |
| `SWIM` | sec_full_text | 8-K | 0001833197 | https://www.sec.gov/Archives/edgar/data/1833197/000183319726000041/ |
| `INSG` | sec_full_text | 8-K/A | 0001022652 | https://www.sec.gov/Archives/edgar/data/1022652/000168316826009415/ |
| `MTN` | sec_full_text | 8-K | 0000812011 | https://www.sec.gov/Archives/edgar/data/812011/000081201126000180/ |
| `LTGO` | sec_full_text | 8-K | 0002056611 | https://www.sec.gov/Archives/edgar/data/2056611/000119312526496297/ |
| `CLFD` | sec_full_text | 8-K | 0000796505 | https://www.sec.gov/Archives/edgar/data/796505/000117184326008013/ |
| `SNPS` | sec_full_text | 8-K | 0000883241 | https://www.sec.gov/Archives/edgar/data/883241/000119312526491035/ |
| `GRML` | sec_full_text | 8-K | 0001907223 | https://www.sec.gov/Archives/edgar/data/1907223/000121390026128964/ |
| `STWI` | sec_full_text | 8-K | 0001999261 | https://www.sec.gov/Archives/edgar/data/1999261/000121390026127827/ |
| `SUNB` | sec_full_text | 8-K | 0002083785 | https://www.sec.gov/Archives/edgar/data/2083785/000162828026077802/ |

## Next actions

1. Confirm target vs acquirer (CIK resolve already preferred target).
2. Pull merger exhibit / CVR agreement into ticker `investor-documents/sec/`.
3. Complete `cvr_terms.json` (`stub=false`, `terms_complete=true`).
4. Nightly sync will sleeve + surface on dashboard.

