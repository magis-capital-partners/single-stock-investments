// Narrow visual supplements: never an automatic acceptance of OCR candidates.
export const ANNOUNCEMENT_REVIEWS=Object.freeze({
 'af5625bbc545e705bb234457ea6843168c0ff57ed71088c68a80c6bea65df4ae':{
   schema:'announcement_visual_review.v1',reviewed_at:'2026-12-16T22:59:20Z',
   reviewer:'Codex visual inspection of both rendered original cover pages',
   source_url:'https://www.sec.gov/Archives/edgar/data/1062579/000119312526491208/d151417dex991.pdf',
   source_sha256:'af5625bbc545e705bb234457ea6843168c0ff57ed71088c68a80c6bea65df4ae',
   pages:139,supplements:[
     {page:1,text:'amdocs. Annual Report 2026.',basis:'Issuer logo, title and year on a graphic cover.'},
     {page:2,text:'[No text]',basis:'Continuation of the decorative cover graphic without lettering or figures.'}
   ],
   scope:'Only the two covers. No OCR, financial values or action terms were taken from them.'
 },
 '7caff09efd4f4149c0f7842b8e8357933cc4781babb72a0dbe9568168dda9bfb':{
   schema:'announcement_visual_review.v1',reviewed_at:'2026-12-16T18:03:55Z',
   reviewer:'Codex visual inspection of rendered original page',
   source_url:'https://www.sec.gov/Archives/edgar/data/1515964/000110465926105148/goro-20260831xex99d14.pdf',
   source_sha256:'7caff09efd4f4149c0f7842b8e8357933cc4781babb72a0dbe9568168dda9bfb',
   pages:386,supplements:[{page:377,text:'28.0 CERTIFICATES. Page 28-1.',
     basis:'Section divider with two horizontal rules, the heading and the page number.'}],
   scope:'Only page 377 of this exhibit. All other pages retain native text. No OCR, financial values or action terms were taken from the divider.'
 },
 '3b5ae7a18da7444a715746c13f1e7c887e2a6ca356d12f0c689432345195f312':{
   "schema": "announcement_visual_review.v1",
   "reviewed_at": "2026-12-16T12:24:49Z",
   "reviewer": "Codex visual inspection of rendered original pages",
   "source_url": "https://www.sec.gov/Archives/edgar/data/1577552/000110465926133074/tm2630976d1_ex99-1.pdf",
   "source_sha256": "3b5ae7a18da7444a715746c13f1e7c887e2a6ca356d12f0c689432345195f312",
   "pages": 83,
   "supplements": [
     {
       "page": 1,
       "text": "Exhibit 99.1. Alibaba Group Holding Limited. NYSE BABA. HKEX 9988 (HKD Counter) 89988 (RMB Counter). Fiscal Year 2027 Interim Report.",
       "basis": "Interim report cover and exchange symbols."
     },
     {
       "page": 83,
       "text": "Alibaba Group Holding Limited. FSC MIX. Printed with soy ink.",
       "basis": "Back cover with printing and paper certification marks."
     }
   ],
   "scope": "Cover pages only. Native extraction supplies the body. No financial values, OCR or action terms come from these supplements."
 },
 '4b731a50c4ee5a8b2371330fa9a881fd087cad1545e1e0c94b5591aa5f41af54':{
   "schema": "announcement_visual_review.v1",
   "reviewed_at": "2026-12-16T12:24:49Z",
   "reviewer": "Codex visual inspection of rendered original pages",
   "source_url": "https://www.sec.gov/Archives/edgar/data/9631/000119312526484394/d144450dex993.pdf",
   "source_sha256": "4b731a50c4ee5a8b2371330fa9a881fd087cad1545e1e0c94b5591aa5f41af54",
   "pages": 232,
   "supplements": [
     {
       "page": 1,
       "text": "Scotiabank. 2026 Annual Report.",
       "basis": "Cover with two buildings and the Scotiabank logo."
     }
   ],
   "scope": "Cover pages only. Native extraction supplies the body. No financial values, OCR or action terms come from these supplements."
 },
 '0627c7b40f8c9061b51141edd6592d6360ca89c6393a0a952717a33feaf5e02a':{
   "schema": "announcement_visual_review.v1",
   "reviewed_at": "2026-12-16T12:24:49Z",
   "reviewer": "Codex visual inspection of rendered original pages",
   "source_url": "https://www.sec.gov/Archives/edgar/data/1000275/000119312526485886/d103290dex991.pdf",
   "source_sha256": "0627c7b40f8c9061b51141edd6592d6360ca89c6393a0a952717a33feaf5e02a",
   "pages": 251,
   "supplements": [
     {
       "page": 251,
       "text": "RBC. rbc.com/ar2026. 81104 (12/2026).",
       "basis": "Back cover with the issuer logo, address and publication identifier."
     }
   ],
   "scope": "Cover pages only. Native extraction supplies the body. No financial values, OCR or action terms come from these supplements."
 },
 '1272b9444b7cbff11ad362f745e3ca9e7375ff5625baaee965e78550d64869fe':{
   "schema": "announcement_visual_review.v1",
   "reviewed_at": "2026-12-16T12:24:49Z",
   "reviewer": "Codex visual inspection of rendered original pages",
   "source_url": "https://www.sec.gov/Archives/edgar/data/1045520/000119312526485993/d179465dex991.pdf",
   "source_sha256": "1272b9444b7cbff11ad362f745e3ca9e7375ff5625baaee965e78550d64869fe",
   "pages": 201,
   "supplements": [
     {
       "page": 1,
       "text": "CIBC. 2026 Annual Report.",
       "basis": "Red cover with CIBC logo and report title."
     }
   ],
   "scope": "Cover pages only. Native extraction supplies the body. No financial values, OCR or action terms come from these supplements."
 },
 'dd27b1c42187bdd34bff426f8cda5f8af7f50696aaf48d47a2cc9a5b82316a34':{
  schema:'announcement_visual_review.v1',reviewed_at:'2026-11-20T15:45:00Z',reviewer:'Codex visual inspection of all seven rendered original divider pages',source_url:'https://www.sec.gov/Archives/edgar/data/1920294/000119312526467904/rzlv-ex99_1.pdf',source_sha256:'dd27b1c42187bdd34bff426f8cda5f8af7f50696aaf48d47a2cc9a5b82316a34',pages:45,
  supplements:[4,9,13,23,29,33,41].map((page,index)=>({page,text:'SECTION '+String(index+1).padStart(2,'0'),basis:'Rendered original section divider: section number, the already extracted native heading, issuer logo and decorative blue background. No additional financial facts or corporate-action terms.'})),
  scope:'Only these seven section dividers in this exact 45-page PDF. Native headings and all other pages retain their original extraction. No OCR candidate, financial value or announcement decision is supplied by this review.'
 },
 '861859d044e64437564b63daf325a93a41a6623f26752cfa7db96e55829f93c9':{
  schema:'announcement_visual_review.v1',reviewed_at:'2026-11-09T17:55:00Z',reviewer:'Codex visual inspection of rendered original pages',source_url:'https://www.sec.gov/Archives/edgar/data/1192448/000119312526450710/gkos-ex99_1.pdf',source_sha256:'861859d044e64437564b63daf325a93a41a6623f26752cfa7db96e55829f93c9',pages:29,
  supplements:[{page:1,text:'GLAUKOS. TRANSFORMING VISION. Investor Presentation. NOVEMBER 2026.',basis:'Cover with issuer logo, presentation title and month; visually read in full.'},{page:28,text:'GLAUKOS. TRANSFORMING VISION.',basis:'Issuer logo and tagline on a blank white page; visually read in full.'}],
  scope:'Only the two flagged pages in this exact PDF. Remaining pages retain the native extraction. No OCR candidate is accepted, and no financial value or announcement decision is supplied by this review.'
 },
 '980d0a7a91a078f64e4e9c80c0108ffccd18bbccf404d64bfa3f1f27f9baba60':{
  schema:'announcement_visual_review.v1',reviewed_at:'2026-11-10T16:52:39Z',reviewer:'Codex visual inspection of rendered original page',source_url:'https://www.sec.gov/Archives/edgar/data/1015820/000101582024000069/exhibit9972023ifrsrpt.pdf',source_sha256:'980d0a7a91a078f64e4e9c80c0108ffccd18bbccf404d64bfa3f1f27f9baba60',pages:372,
  supplements:[{page:1,text:'Exhibit 99.7. QIAGEN N.V. IFRS Annual Report 2023. QIAGEN.',basis:'Rendered original cover: issuer, report title, year and logos; background photograph of laboratory equipment and a technician. No financial values or reverse-split terms are supplied.'}],
  scope:'Only the cover in this exact PDF. All remaining pages retain native text extraction; no OCR candidate, financial value or announcement decision is supplied by this review.'
 }
});
export function applyAnnouncementReview(result,digest){
 const review=ANNOUNCEMENT_REVIEWS[digest];if(!review||result.schema!=='announcement_text.v1'||result.complete||result.pages!==review.pages||!Array.isArray(result.review_pages)||result.review_pages.join(',')!==review.supplements.map(p=>p.page).join(','))return result;
 return {...result,complete:true,text:result.text+'\n\n'+review.supplements.map(p=>'[Visually verified page '+p.page+']\n'+p.text).join('\n\n'),visual_review:review,OCR_admitted_to_signals:false};
}

// This exhibit is a scan. The review is a source disposition, never an OCR transcript.
// Only the source title is exposed to announcement search. The full original and the
// scope of this decision must be archived before the filing job can finish.
export const REVIEWED_SCAN = Object.freeze({
  schema:'announcement_section_review.v1',
  source_url:'https://www.sec.gov/Archives/edgar/data/1027552/000102755226000131/English0926.pdf',
  source_sha256:'3bca0be3f7f02635c853cde9ba88fd127581c811e5199c760cc63bb45ec05619',
  bytes:54150808, pages:232, reviewed_at:'2026-12-16T12:28:34Z',
  reviewer:'Codex visual inspection of rendered SEC exhibit',
  title:'Banco Santander Chile. Interim consolidated financial statements. September 30, 2026.',
  scope:'Cover, contents, significant events (49-50), equity (143-147), subsequent events (231), back cover. Full-document OCR used only to locate candidates.',
  findings:'Note 28 shows unchanged ordinary share count. Notes 5 and 49 disclose no issuer share consolidation. No announcement terms admitted.',
  full_transcription:false, OCR_admitted_to_signals:false, financial_values_admitted:false
});
