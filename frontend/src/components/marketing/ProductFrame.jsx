// ---------------------------------------------------------------------------
// The frame every product screenshot on the marketing site sits in.
//
// One component so the presentation can never drift shot to shot: same chrome,
// same border, same radius, same shadow, same caption treatment. The label in
// the chrome bar names the screen shown inside, which keeps the frames feeling
// like product surfaces rather than decorative mockups.
//
// Shots are branded product visuals rendered from the app's design system and
// shipped as WebP. `width`/`height` are the file's intrinsic pixels - always
// pass them, or the image reserves no space and the page reflows as it loads.
//
// `mobileSrc` is a separately-rendered portrait shot, not a scaled-down desktop
// one: a 1500px-wide screen shrunk into a 360px column is unreadable.
//
// By default screenshots scale to the available width on every breakpoint so no
// content is clipped. Pass `scrollable` when a wide screenshot must keep a
// readable minimum width and pan horizontally inside the frame on small screens.
// ---------------------------------------------------------------------------

export default function ProductFrame({
  src,
  mobileSrc,
  alt,
  width,
  height,
  mobileWidth,
  mobileHeight,
  label,
  caption,
  priority = false,
  scrollable = false,
  className = '',
}) {
  const img = (
    <img
      src={src}
      alt={alt}
      width={width}
      height={height}
      loading={priority ? 'eager' : 'lazy'}
      // The hero shot is the LCP element, so it must not wait in the lazy queue
      // or be decoded off the critical path.
      fetchpriority={priority ? 'high' : undefined}
      decoding={priority ? 'sync' : 'async'}
      className={`block h-auto max-w-full ${scrollable ? 'w-auto min-w-[680px] max-w-none md:min-w-0 md:w-full' : 'w-full'}`}
    />
  )

  return (
    // min-w-0 prevents wide media from stretching grid/flex columns and causing page overflow.
    <figure className={`m-0 w-full min-w-0 max-w-full ${className}`}>
      <div className="max-w-full overflow-hidden rounded-xl border border-line bg-surface shadow-[0_1px_2px_rgba(11,16,36,0.06),0_18px_40px_-24px_rgba(11,16,36,0.35)]">
        {/* Browser chrome. Decorative, so it is hidden from assistive tech -
            the alt text on the image below carries the meaning. */}
        <div
          className="flex min-w-0 items-center gap-2 border-b border-line bg-inset px-3 py-2"
          aria-hidden="true"
        >
          <span className="flex shrink-0 gap-1.5">
            <span className="h-2.5 w-2.5 rounded-full border border-line bg-surface" />
            <span className="h-2.5 w-2.5 rounded-full border border-line bg-surface" />
            <span className="h-2.5 w-2.5 rounded-full border border-line bg-surface" />
          </span>
          {label && (
            <span className="ml-2 min-w-0 truncate rounded-md bg-surface px-2 py-0.5 text-[11px] font-medium text-muted">
              {label}
            </span>
          )}
        </div>

        {mobileSrc ? (
          <picture className="block max-w-full">
            <source
              media="(max-width: 767px)"
              srcSet={mobileSrc}
              width={mobileWidth}
              height={mobileHeight}
            />
            {img}
          </picture>
        ) : scrollable ? (
          <div className="max-w-full overflow-x-auto md:overflow-x-visible">{img}</div>
        ) : (
          <div className="max-w-full overflow-hidden">{img}</div>
        )}
      </div>

      {(caption || (scrollable && !mobileSrc)) && (
        <figcaption className="mt-3 text-sm text-muted">
          {scrollable && !mobileSrc && (
            <span className="mr-1.5 md:hidden" aria-hidden="true">
              Swipe across the screenshot to see the rest.
            </span>
          )}
          {caption}
        </figcaption>
      )}
    </figure>
  )
}
