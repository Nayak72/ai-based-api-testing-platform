import { useQuery, useMutation, useQueryClient, keepPreviousData } from '@tanstack/react-query'
import { runsApi, reportsApi } from '../api/endpoints'

export function useRuns(page = 1, pageSize = 20, specId?: string, status?: string) {
  return useQuery({
    queryKey: ['runs', page, pageSize, specId, status],
    queryFn: () => runsApi.list({ page, page_size: pageSize, spec_id: specId, status }),
    placeholderData: keepPreviousData,
  })
}

export function useRun(runId: string) {
  return useQuery({
    queryKey: ['run', runId],
    queryFn: () => runsApi.get(runId),
    enabled: !!runId,
    placeholderData: keepPreviousData,
    refetchInterval: (query) => {
      const data = query.state.data?.data
      const runSt = data?.status
      const analysisSt = data?.analysis_status
      if (runSt === 'pending' || runSt === 'running' || analysisSt === 'pending' || analysisSt === 'running') {
        return 1800
      }
      return false
    },
  })
}

export function useRunAnalysis(runId: string, isAnalyzing: boolean) {
  return useQuery({
    queryKey: ['run-analysis', runId],
    queryFn: () => runsApi.getAnalysis(runId),
    enabled: !!runId,
    placeholderData: keepPreviousData,
    refetchInterval: isAnalyzing ? 1800 : false,
  })
}

export function useRunFindings(runId: string, isAnalyzing: boolean) {
  return useQuery({
    queryKey: ['run-findings', runId],
    queryFn: () => runsApi.getFindings(runId),
    enabled: !!runId,
    placeholderData: keepPreviousData,
    refetchInterval: isAnalyzing ? 2000 : false,
  })
}

export function useRunResults(runId: string, page = 1, pageSize = 50, status?: string, category?: string) {
  return useQuery({
    queryKey: ['run-results', runId, page, pageSize, status, category],
    queryFn: () => runsApi.results(runId, { page, page_size: pageSize, status, category }),
    enabled: !!runId,
    placeholderData: keepPreviousData,
  })
}

export function useRunResult(runId: string, resultId: string) {
  return useQuery({
    queryKey: ['run-result', runId, resultId],
    queryFn: () => runsApi.result(runId, resultId),
    enabled: !!runId && !!resultId,
    refetchInterval: (query) => {
      const analysis = query.state.data?.data.analysis
      const runSt = analysis?.run_analysis_status ?? analysis?.status
      return runSt === 'pending' || runSt === 'running' ? 1800 : false
    },
  })
}

export function useCreateRun() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (data: { spec_id: string; name: string; config?: any }) => runsApi.create(data),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['runs'] })
    },
  })
}

export function useCancelRun() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (runId: string) => runsApi.cancel(runId),
    onSuccess: (_, runId) => {
      queryClient.invalidateQueries({ queryKey: ['run', runId] })
      queryClient.invalidateQueries({ queryKey: ['runs'] })
    },
  })
}

export function useRetryFailed() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (runId: string) => runsApi.retryFailed(runId),
    onSuccess: (_, runId) => {
      queryClient.invalidateQueries({ queryKey: ['run', runId] })
      queryClient.invalidateQueries({ queryKey: ['run-results', runId] })
      queryClient.invalidateQueries({ queryKey: ['runs'] })
    },
  })
}

export function useAnalyzeRun() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (runId: string) => runsApi.analyze(runId),
    onSuccess: (_, runId) => {
      queryClient.invalidateQueries({ queryKey: ['run', runId] })
      queryClient.invalidateQueries({ queryKey: ['run-analysis', runId] })
      queryClient.invalidateQueries({ queryKey: ['run-findings', runId] })
      queryClient.invalidateQueries({ queryKey: ['run-results', runId] })
      queryClient.invalidateQueries({ queryKey: ['run-result', runId] })
      queryClient.invalidateQueries({ queryKey: ['report-by-run', runId] })
      queryClient.invalidateQueries({ queryKey: ['reports'] })
    },
  })
}

export function useRetryRunAnalysis() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (runId: string) => runsApi.retryAnalysis(runId),
    onSuccess: (_, runId) => {
      queryClient.invalidateQueries({ queryKey: ['run', runId] })
      queryClient.invalidateQueries({ queryKey: ['run-analysis', runId] })
      queryClient.invalidateQueries({ queryKey: ['run-findings', runId] })
    },
  })
}

export function useReports(page = 1, pageSize = 20) {
  return useQuery({
    queryKey: ['reports', page, pageSize],
    queryFn: () => reportsApi.list({ page, page_size: pageSize }),
  })
}

export function useReportByRun(runId: string) {
  return useQuery({
    queryKey: ['report-by-run', runId],
    queryFn: () => reportsApi.getByRun(runId),
    enabled: !!runId,
  })
}

export function useGenerateReport() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: ({ runId, format }: { runId: string; format: 'html' | 'pdf' | 'both' }) => reportsApi.generate(runId, format),
    onSuccess: (_, { runId }) => {
      queryClient.invalidateQueries({ queryKey: ['report-by-run', runId] })
      queryClient.invalidateQueries({ queryKey: ['reports'] })
    },
  })
}

export function useDownloadReport() {
  return useMutation({
    mutationFn: ({ reportId, format }: { reportId: string; format: 'html' | 'pdf' | 'csv' }) => reportsApi.download(reportId, format),
  })
}
