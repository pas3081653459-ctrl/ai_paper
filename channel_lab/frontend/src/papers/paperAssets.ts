import {papers} from './catalog'
// The public deployment links to publishers instead of redistributing PDFs.
const sources: Record<string, string> = {
 '01':'1512.03385',
 '02':'https://storage.googleapis.com/deepmind-media/alphago/AlphaGoNaturePaper.pdf',
 '03':'1712.01815', '04':'1706.03762',
 '05':'https://cdn.openai.com/research-covers/language-unsupervised/language_understanding_paper.pdf',
 '06':'1810.04805',
 '07':'https://cdn.openai.com/better-language-models/language_models_are_unsupervised_multitask_learners.pdf',
 '08':'2005.14165', '09':'2001.08361', '10':'2010.11929', '11':'2006.11239',
 '12':'2103.00020', '13':'2203.02155', '14':'2201.11903', '15':'2203.15556',
 '17':'2302.13971', '18':'2303.08774', '19':'2304.08485', '20':'2304.02643',
 '21':'2210.03629', '22':'2302.04761', '23':'2401.04088', '24':'2501.12948', '25':'2505.15809'
}
export const externalPapers = import.meta.env.MODE === 'hosted'
export function paperPdf(id:string,page?:number){
 const paper=papers.find(p=>p.id===id)
 if(!paper)throw new Error(`Unknown paper: ${id}`)
 const source=sources[id]
 const url=externalPapers
  ? (source.startsWith('https://')?source:`https://arxiv.org/pdf/${source}`)
  : `${import.meta.env.BASE_URL}papers/${encodeURIComponent(paper.file)}`
 return page?`${url}#page=${page}&view=FitH`:url
}
