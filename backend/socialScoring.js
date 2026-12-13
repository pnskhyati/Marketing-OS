/**
 * Lead scoring for public comments / mentions (Facebook, Instagram, X).
 *
 * One implementation for all three channels. When the Python AI service is enabled the decision is
 * made there (POST /v1/leads/social-comment); otherwise the original in-process rules run. Service
 * errors are raised, never replaced by a made-up score.
 */
const aiService = require('./aiService');
const agentFramework = require('./agentFramework');

const JS_TEMPS = ['hot', 'warm', 'cold'];

/**
 * @param {string} text  comment / mention text
 * @param {{leadScore?: any, leadTemperature?: any}} scored  the model's proposal
 * @param {{temperatureFallback?: boolean}} opts  false for X (always falls back to 55)
 * @returns {Promise<{intent: string, score: number, scoreBand: string, temperature: string, captureLead: boolean}>}
 */
async function scoreSocialComment(text, scored = {}, { temperatureFallback = true } = {}) {
  if (aiService.enabled()) {
    const body = { text: text ?? '', temperatureFallback };
    if (scored.leadScore !== undefined) body.leadScore = scored.leadScore;
    if (scored.leadTemperature !== undefined) body.leadTemperature = scored.leadTemperature;
    return aiService.post('/v1/leads/social-comment', body);
  }
  return scoreSocialCommentJS(text, scored, { temperatureFallback });
}

function scoreSocialCommentJS(text, scored = {}, { temperatureFallback = true } = {}) {
  const signals = agentFramework.detectSignals(text);
  const isPraise = agentFramework.PRAISE_PATTERN.test(String(text || '').trim());
  const intent = isPraise ? 'SOCIAL_ENGAGEMENT' : 'GENERAL_QUERY';
  // Facebook/Instagram matched case-insensitively; X matched exactly (and never used it for the score).
  const rawTemp = temperatureFallback ? String(scored.leadTemperature || '').toLowerCase() : scored.leadTemperature;
  const temperature = JS_TEMPS.includes(rawTemp) ? rawTemp : 'warm';
  const llmScore = Number.isFinite(Number(scored.leadScore))
    ? Math.max(0, Math.min(100, Math.round(Number(scored.leadScore))))
    : temperatureFallback
      ? temperature === 'hot' ? 85 : temperature === 'cold' ? 25 : 55
      : 55;
  const ruleScore = agentFramework.calculateRuleScore({ signals });
  const score = Math.round(ruleScore * 0.5 + llmScore * 0.5);
  return {
    intent,
    score,
    scoreBand: agentFramework.scoreBandFromScore(score),
    temperature: agentFramework.temperatureFromScore(score),
    captureLead: agentFramework.shouldCaptureLead({ intent, message: text, signals, confidence: isPraise ? 0.9 : 0.5 }),
  };
}

module.exports = { scoreSocialComment, scoreSocialCommentJS };
