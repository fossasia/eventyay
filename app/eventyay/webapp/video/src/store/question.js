import api from 'lib/api'
import { createQuestionStore } from './questionStore.js'

export default createQuestionStore(() => api)
