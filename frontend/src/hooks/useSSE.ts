import { useEffect, useState, useRef, useCallback } from 'react'
import { AgentEvent } from '../api/endpoints'

interface UseSSEOptions {
  onEvent?: (event: AgentEvent) => void
  onError?: (err: any) => void
  onComplete?: () => void
  terminal?: boolean
}

export function useSSE(sessionId: string | null, options: UseSSEOptions = {}) {
  const [events, setEvents] = useState<AgentEvent[]>([])
  const [isConnected, setIsConnected] = useState(false)
  const [isCompleted, setIsCompleted] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const eventSourceRef = useRef<EventSource | null>(null)
  const seenIds = useRef(new Set<string>())
  const pendingRef = useRef<AgentEvent[]>([])
  const flushTimerRef = useRef<number | null>(null)
  const optionsRef = useRef(options)

  useEffect(() => {
    optionsRef.current = options
  }, [options])

  const flushEvents = useCallback(() => {
    if (flushTimerRef.current !== null) {
      window.clearTimeout(flushTimerRef.current)
      flushTimerRef.current = null
    }
    if (!pendingRef.current.length) return
    const batch = pendingRef.current
    pendingRef.current = []
    setEvents((prev) => [...prev, ...batch])
  }, [])

  const clearEvents = useCallback(() => {
    pendingRef.current = []
    setEvents([])
  }, [])

  useEffect(() => {
    seenIds.current.clear()
    pendingRef.current = []
    setEvents([])
    setIsCompleted(false)
    setIsConnected(false)
    setError(null)
    if (!sessionId) return

    const apiBaseUrl = import.meta.env.VITE_API_BASE_URL || '/api/v1'
    const es = new EventSource(`${apiBaseUrl}/sessions/${sessionId}/events`, { withCredentials: true })
    eventSourceRef.current = es

    es.onopen = () => {
      setIsConnected(true)
      setError(null)
    }

    es.onmessage = (e) => {
      try {
        const parsed: AgentEvent = JSON.parse(e.data)
        if (parsed.event_id && seenIds.current.has(parsed.event_id)) return
        if (parsed.event_id) seenIds.current.add(parsed.event_id)
        pendingRef.current.push(parsed)
        const isTerminal = ['session_done', 'session_error', 'session_cancelled', 'session_interrupted'].includes(parsed.step)
        if (isTerminal) {
          flushEvents()
          setIsCompleted(true)
          setIsConnected(false)
          optionsRef.current.onEvent?.(parsed)
          optionsRef.current.onComplete?.()
          es.close()
          return
        }
        optionsRef.current.onEvent?.(parsed)
        if (flushTimerRef.current === null) {
          flushTimerRef.current = window.setTimeout(flushEvents, 120)
        }
      } catch (err) {
        console.error('Failed to parse SSE event data', err)
      }
    }

    es.onerror = (err) => {
      flushEvents()
      setIsConnected(false)
      setError(es.readyState === EventSource.CLOSED ? 'Disconnected' : 'Reconnecting…')
      optionsRef.current.onError?.(err)
    }

    return () => {
      if (flushTimerRef.current !== null) {
        window.clearTimeout(flushTimerRef.current)
        flushTimerRef.current = null
      }
      es.close()
      setIsConnected(false)
    }
  }, [sessionId, flushEvents])

  useEffect(() => {
    if (options.terminal) {
      flushEvents()
      eventSourceRef.current?.close()
      setIsConnected(false)
      setIsCompleted(true)
    }
  }, [options.terminal, sessionId, flushEvents])

  return {
    events,
    isConnected,
    isCompleted,
    error,
    clearEvents,
  }
}
