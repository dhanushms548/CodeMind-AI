import axios from 'axios'

const api = axios.create({
  baseURL: import.meta.env.VITE_API_BASE_URL || 'http://localhost:8001',
  timeout: 90000,
})

export async function getHealth() {
  return (await api.get('/api/health')).data
}

export async function analyzeCode(payload) {
  return (await api.post('/api/code/analyze', payload)).data
}

export async function correctCode(payload) {
  return (await api.post('/api/code/correct', payload)).data
}

export async function executeCode(payload) {
  return (await api.post('/api/code/execute', payload)).data
}

export function getApiError(error) {
  const data = error.response?.data
  const detail = data?.detail

  if (typeof detail === 'string') {
    return detail
  }

  if (data?.setup_instructions) {
    return data.setup_instructions
  }

  return error.message || 'The request could not be completed.'
}
