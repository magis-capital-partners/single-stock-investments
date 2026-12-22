# CVR discovery — 2026-12-22

**UTC:** 2026-12-22T00:00:42Z  
**SEC ok:** True  
**SEC added:** 19  
**CSV/inbox / free-news added:** 19  
**Stubs created:** 19  
**Unhealthy streak:** False  

Context-tier candidates / stubs stay off the **CVRs** filter until `cvr_terms.json` has `stub=false` and `terms_complete=true` with max payout or milestones.

Free auto feeds: SEC EFTS, Google News RSS, SEC Atom (no API keys).

## Stub folders created

- `STI/` (+ skeleton terms / evidence / manifest)
- `HRTX/` (+ skeleton terms / evidence / manifest)
- `DTST/` (+ skeleton terms / evidence / manifest)
- `NGVT/` (+ skeleton terms / evidence / manifest)
- `DBCA/` (+ skeleton terms / evidence / manifest)
- `INDP/` (+ skeleton terms / evidence / manifest)
- `IACQ/` (+ skeleton terms / evidence / manifest)
- `AXIN/` (+ skeleton terms / evidence / manifest)
- `ESOA/` (+ skeleton terms / evidence / manifest)
- `LMAT/` (+ skeleton terms / evidence / manifest)
- `TRMB/` (+ skeleton terms / evidence / manifest)
- `STRL/` (+ skeleton terms / evidence / manifest)
- `VMAR/` (+ skeleton terms / evidence / manifest)
- `HEI/` (+ skeleton terms / evidence / manifest)
- `BSEM/` (+ skeleton terms / evidence / manifest)
- `ATNM/` (+ skeleton terms / evidence / manifest)
- `ANNA/` (+ skeleton terms / evidence / manifest)
- `HRMY/` (+ skeleton terms / evidence / manifest)
- `ESE/` (+ skeleton terms / evidence / manifest)

## New candidates

| Ticker | Source | Form | CIK | Hint |
|--------|--------|------|-----|------|
| `STI` | sec_full_text | 8-K | 0001881551 | https://www.sec.gov/Archives/edgar/data/1881551/000121390026130177/ |
| `HRTX` | sec_full_text | PREM14A | 0000818033 | https://www.sec.gov/Archives/edgar/data/818033/000114036126048915/ |
| `DTST` | sec_full_text | 8-K | 0001419951 | https://www.sec.gov/Archives/edgar/data/1419951/000173112226001536/ |
| `NGVT` | sec_full_text | 8-K | 0001653477 | https://www.sec.gov/Archives/edgar/data/1653477/000114036126048221/ |
| `DBCA` | sec_full_text | 8-K | 0002095161 | https://www.sec.gov/Archives/edgar/data/2095161/000121390026130594/ |
| `INDP` | sec_full_text | 8-K | 0001857044 | https://www.sec.gov/Archives/edgar/data/1857044/000149315226057279/ |
| `IACQ` | sec_full_text | 8-K | 0002122505 | https://www.sec.gov/Archives/edgar/data/2122505/000110465926139299/ |
| `AXIN` | sec_full_text | 8-K | 0002057030 | https://www.sec.gov/Archives/edgar/data/2057030/000121390026129877/ |
| `ESOA` | sec_full_text | 8-K | 0001357971 | https://www.sec.gov/Archives/edgar/data/1357971/000110465926137948/ |
| `LMAT` | sec_full_text | 8-K | 0001158895 | https://www.sec.gov/Archives/edgar/data/1158895/000119312526500378/ |
| `TRMB` | sec_full_text | 8-K | 0000864749 | https://www.sec.gov/Archives/edgar/data/864749/000086474926000125/ |
| `STRL` | sec_full_text | 8-K | 0000874238 | https://www.sec.gov/Archives/edgar/data/874238/000087423826000128/ |
| `VMAR` | sec_full_text | 8-K | 0001813783 | https://www.sec.gov/Archives/edgar/data/1813783/000110465926138062/ |
| `HEI` | sec_full_text | 8-K | 0000046619 | https://www.sec.gov/Archives/edgar/data/46619/000004661926000023/ |
| `BSEM` | sec_full_text | 8-K | 0001658678 | https://www.sec.gov/Archives/edgar/data/1658678/000119312526498451/ |
| `ATNM` | sec_full_text | 8-K | 0001388320 | https://www.sec.gov/Archives/edgar/data/1388320/000121390026131128/ |
| `ANNA` | sec_full_text | 8-K | 0001845123 | https://www.sec.gov/Archives/edgar/data/1845123/000184512326000009/ |
| `HRMY` | sec_full_text | 8-K | 0001802665 | https://www.sec.gov/Archives/edgar/data/1802665/000110465926137591/ |
| `ESE` | sec_full_text | 8-K/A | 0000866706 | https://www.sec.gov/Archives/edgar/data/866706/000110465926138449/ |

## Next actions

1. Confirm target vs acquirer (CIK resolve already preferred target).
2. Pull merger exhibit / CVR agreement into ticker `investor-documents/sec/`.
3. Complete `cvr_terms.json` (`stub=false`, `terms_complete=true`).
4. Nightly sync will sleeve + surface on dashboard.

