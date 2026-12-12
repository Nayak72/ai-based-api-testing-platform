import { lazy, Suspense } from 'react'
import { Routes, Route, Navigate } from 'react-router-dom'
import { Layout } from './components/layout/Layout'
import { LoginForm } from './auth/LoginForm'
import { RegisterForm } from './auth/RegisterForm'
import { useAuth } from './hooks/useAuth'

const Dashboard = lazy(() => import('./pages/Dashboard').then((m) => ({ default: m.Dashboard })))
const SpecsList = lazy(() => import('./pages/SpecsList').then((m) => ({ default: m.SpecsList })))
const SpecUpload = lazy(() => import('./pages/SpecUpload').then((m) => ({ default: m.SpecUpload })))
const SpecDetail = lazy(() => import('./pages/SpecDetail').then((m) => ({ default: m.SpecDetail })))
const TestCases = lazy(() => import('./pages/TestCases').then((m) => ({ default: m.TestCases })))
const RunDetail = lazy(() => import('./pages/RunDetail').then((m) => ({ default: m.RunDetail })))
const RunResultDetail = lazy(() => import('./pages/RunResultDetail').then((m) => ({ default: m.RunResultDetail })))
const RunHistory = lazy(() => import('./pages/RunHistory').then((m) => ({ default: m.RunHistory })))
const ReportView = lazy(() => import('./pages/ReportView').then((m) => ({ default: m.ReportView })))
const ReportsList = lazy(() => import('./pages/ReportsList').then((m) => ({ default: m.ReportsList })))
const Settings = lazy(() => import('./pages/Settings').then((m) => ({ default: m.Settings })))
const QuickTest = lazy(() => import('./pages/QuickTest').then((m) => ({ default: m.QuickTest })))
const KnowledgeBase = lazy(() => import('./pages/KnowledgeBase').then((m) => ({ default: m.KnowledgeBase })))
const NewSession = lazy(() => import('./pages/NewSession').then((m) => ({ default: m.NewSession })))
const SessionDetail = lazy(() => import('./pages/SessionDetail').then((m) => ({ default: m.SessionDetail })))

function PageFallback() {
  return (
    <div className="space-y-4 py-6" aria-busy="true" aria-label="Loading workspace">
      <div className="h-7 w-56 rounded-lg bg-zinc-200/70 dark:bg-zinc-800" />
      <div className="h-36 w-full rounded-xl bg-zinc-200/50 dark:bg-zinc-800/70" />
    </div>
  )
}

function ProtectedRoute({ children }: { children: React.ReactNode }) {
  const { user, loading } = useAuth()

  if (loading) {
    return (
      <div className="min-h-screen flex items-center justify-center">
        <div className="animate-spin rounded-full h-10 w-10 border-3 border-brand-500 border-t-transparent" />
      </div>
    )
  }

  if (!user) {
    return <Navigate to="/login" replace />
  }

  return <>{children}</>
}

function PublicRoute({ children }: { children: React.ReactNode }) {
  const { user, loading } = useAuth()

  if (loading) {
    return (
      <div className="min-h-screen flex items-center justify-center">
        <div className="animate-spin rounded-full h-10 w-10 border-3 border-brand-500 border-t-transparent" />
      </div>
    )
  }

  if (user) {
    return <Navigate to="/" replace />
  }

  return <>{children}</>
}

export function App() {
  return (
    <Routes>
      <Route path="/login" element={<PublicRoute><LoginForm /></PublicRoute>} />
      <Route path="/register" element={<PublicRoute><RegisterForm /></PublicRoute>} />
      <Route
        path="/*"
        element={
          <ProtectedRoute>
            <Layout>
              <Suspense fallback={<PageFallback />}>
                <Routes>
                  <Route path="/" element={<Dashboard />} />
                  <Route path="/sessions/new" element={<NewSession />} />
                  <Route path="/sessions/:id" element={<SessionDetail />} />
                  <Route path="/quick-test" element={<QuickTest />} />
                  <Route path="/knowledge-base" element={<KnowledgeBase />} />
                  <Route path="/specs" element={<SpecsList />} />
                  <Route path="/specs/upload" element={<SpecUpload />} />
                  <Route path="/specs/:specId" element={<SpecDetail />} />
                  <Route path="/specs/:specId/test-cases" element={<TestCases />} />
                  <Route path="/runs" element={<RunHistory />} />
                  <Route path="/runs/:runId" element={<RunDetail />} />
                  <Route path="/runs/:runId/results/:resultId" element={<RunResultDetail />} />
                  <Route path="/reports" element={<ReportsList />} />
                  <Route path="/reports/:runId" element={<ReportView />} />
                  <Route path="/settings" element={<Settings />} />
                </Routes>
              </Suspense>
            </Layout>
          </ProtectedRoute>
        }
      />
    </Routes>
  )
}

export default App
