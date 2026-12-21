export class ScheduleApiError extends Error {
  readonly detail?: string

  constructor(status: number, body: unknown) {
    super(`HTTP error ${status}: ${JSON.stringify(body)}`)
    if (status === 400 && body && typeof body === 'object' && 'detail' in body && typeof body.detail === 'string') {
      this.detail = body.detail.trim() || undefined
    }
  }
}
