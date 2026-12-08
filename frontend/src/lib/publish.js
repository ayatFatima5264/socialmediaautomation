// Interpret a Post returned by the publish endpoint. A simulated adapter is
// never a successful social publication: no platform received the post.

export function isSimulated(post) {
  return (
    post?.status === 'simulated' ||
    (typeof post?.external_id === 'string' && post.external_id.startsWith('sim_'))
  )
}

export function publishOutcome(post, platformLabel = 'the platform') {
  if (!post || post.status === 'failed') {
    return {
      ok: false,
      simulated: false,
      message: post?.error || `Publish to ${platformLabel} failed`,
    }
  }
  if (isSimulated(post)) {
    return {
      ok: false,
      simulated: true,
      message: `Simulation only. No ${platformLabel} account received this post.`,
    }
  }
  return { ok: true, simulated: false, message: `Published to ${platformLabel}` }
}
