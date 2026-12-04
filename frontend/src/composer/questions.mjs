// R4 A22: focused questions, asked only when a missing detail could change the
// output or the cost, and only about choices the selected profile can honour
// (ChatGPT composer verdict M4). Pure and offline.
//
// - The fixed synthetic profile ignores aspect, style, scene and duration
//   wording (backend/synthetic_scene_plan.py), so it asks nothing.
// - The Wan 2.6 profile renders one fixed 1280x720 16:9 segment of 5 s
//   (stitched paid jobs are disabled in R4), so aspect and scene questions
//   are not asked either. Duration/cost is material; style is optional.
// - Answers belong to one draft version: answersKey(job) changes whenever the
//   draft is revised, and the UI starts a fresh answer set for the new key.
// - A material question must be answered or its stated default explicitly
//   accepted before confirmation; only optional questions can be skipped.
const STYLE = /\b(style|cinematic|animated|animation|cartoon|realistic|photoreal\w*|watercolou?r|sketch|3d|documentary|noir)\b/i

export const PROFILE_CAPABILITIES = Object.freeze({
  'synthetic-300s': Object.freeze({ duration: false, aspect: false, style: false, scenes: false }),
  'wan26-single-5s-720p-v1': Object.freeze({ duration: true, aspect: false, style: true, scenes: false }),
})

export function focusedQuestions(prompt, plan) {
  if (typeof prompt !== 'string' || !plan || typeof plan.paid !== 'boolean' ||
      typeof plan.profile !== 'string') {
    throw new TypeError('Prompt and server plan required')
  }
  const caps = PROFILE_CAPABILITIES[plan.profile]
  if (!caps) return [] // unknown profile: ask nothing it might not honour
  const questions = []
  if (caps.duration && plan.paid) {
    questions.push({ id: 'duration', material: true,
      text: `This request is ${plan.duration_s} seconds and is estimated at $${(plan.estimated_cents / 100).toFixed(2)}. Is that the length and cost you want?`,
      defaultLabel: `Keep ${plan.duration_s} seconds` })
  }
  const words = prompt.trim().split(/\s+/).filter(Boolean).length
  if (caps.style && words < 12 && !STYLE.test(prompt)) {
    questions.push({ id: 'style', material: false,
      text: 'Your prompt is short. Do you want to name a visual style (for example cinematic, animated or documentary)?' })
  }
  return questions.slice(0, 3)
}

export function answersKey(job) {
  if (!job || typeof job.job_id !== 'string' || !Number.isSafeInteger(job.draft_version)) {
    throw new TypeError('Versioned draft required')
  }
  return job.job_id + ':' + job.draft_version
}

// responses: Map/object of question id -> 'answered' | 'accepted-default' | 'skipped'
export function readyToConfirm(questions, responses) {
  const get = id => responses instanceof Map ? responses.get(id) : responses?.[id]
  return questions.every(question => {
    const response = get(question.id)
    if (question.material) return response === 'answered' || response === 'accepted-default'
    return true
  })
}

export function openQuestions(questions, responses) {
  const get = id => responses instanceof Map ? responses.get(id) : responses?.[id]
  return questions.filter(question => get(question.id) === undefined)
}
