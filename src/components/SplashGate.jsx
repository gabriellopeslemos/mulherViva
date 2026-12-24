import { useEffect, useState } from 'react'
import { AnimatePresence, motion, useReducedMotion } from 'framer-motion'
import { buildSpiralPath } from '../lib/spiral'

const SPLASH_MS = 1800

const spiralPath = buildSpiralPath()

// First-load splash: covers the page while the spiral draws itself, then fades
// out. The app mounts underneath right away. Skipped with reduced motion.
export default function SplashGate({ children }) {
  const prefersReducedMotion = useReducedMotion()
  const [done, setDone] = useState(false)

  useEffect(() => {
    const timer = setTimeout(() => setDone(true), SPLASH_MS)
    return () => clearTimeout(timer)
  }, [])

  return (
    <>
      {children}
      <AnimatePresence>
        {!done && !prefersReducedMotion && (
          <motion.div
            className="splash"
            aria-hidden="true"
            exit={{ opacity: 0 }}
            transition={{ duration: 0.5 }}
          >
            <svg className="splash__spiral" viewBox="0 0 400 400">
              <path className="splash__spiral-ghost" d={spiralPath} />
              <motion.path
                className="splash__spiral-line"
                d={spiralPath}
                initial={{ pathLength: 0 }}
                animate={{ pathLength: 1 }}
                transition={{ duration: 1.5, ease: [0.65, 0, 0.35, 1] }}
              />
            </svg>
          </motion.div>
        )}
      </AnimatePresence>
    </>
  )
}
