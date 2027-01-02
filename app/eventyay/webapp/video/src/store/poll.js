import api from 'lib/api'
import { createPollStore } from './pollStore.js'

export default createPollStore(() => api)
