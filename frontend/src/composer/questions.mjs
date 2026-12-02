// R4 A22: focused questions, asked only when a missing detail could change the
// output or the cost. At most three; each can be skipped. Pure and offline.
const ASPECT = /\b(16:9|9:16|1:1|vertical|portrait|square|landscape|widescreen)\b/i
const STYLE = /\b(style|cinematic|animated|animation|cartoon|realistic|photoreal\w*|watercolou?r|sketch|3d|documentary|noir)\b/i
const SCENES = /\b(scene|scenes|shot|shots|cut|cuts|sequence)\b/i

export function focusedQuestions(prompt, plan) {
  if (typeof prompt !== 'string' || !plan || typeof plan.paid !== 'boolean') {
    throw new TypeError('Prompt and server plan required')
  }
  const questions = []
  // Ask only what the selected profile can honour (ChatGPT A21-M4). The fixed
  // synthetic profile ignores aspect, style and scene wording, so it asks nothing.
  if (!plan.paid) return questions
  // Duration only matters where it changes cost: paid profiles (L5).
  if (plan.paid) {
    questions.push({ id: 'duration', text: `This request is ${plan.duration_s} seconds and is estimated at $${(plan.estimated_cents / 100).toFixed(2)}. Is that the length you want?` })
  }
  if (!ASPECT.test(prompt)) {
    questions.push({ id: 'aspect', text: 'Should the video be landscape 16:9 (default), vertical 9:16 or square 1:1?' })
  }
  const words = prompt.trim().split(/\s+/).filter(Boolean).length
  if (words < 12 && !STYLE.test(prompt)) {
    questions.push({ id: 'style', text: 'Your prompt is short. Do you want to name a visual style (for example cinematic, animated or documentary)?' })
  }
  if (plan.segments?.length > 1 && !SCENES.test(prompt) && questions.length < 3) {
    questions.push({ id: 'scenes', text: `The video has ${plan.segments.length} segments. Do you want to say what happens in each?` })
  }
  return questions.slice(0, 3)
}
