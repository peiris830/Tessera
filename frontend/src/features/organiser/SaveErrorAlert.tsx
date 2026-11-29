import { Alert, Button, Group, Stack, Text } from '@mantine/core'
import { IconAlertTriangle } from '@tabler/icons-react'
import { ApiRequestError } from '../../api/catalogue'
import { useSession } from '../../auth/session'

/**
 * Why a save or publish failed, in plain language, with the way forward:
 * an expired session offers sign-in, a conflicting change offers a reload, and every API
 * error shows its reference (correlation ID) so the matching log line can be found.
 */
export function SaveErrorAlert({ error, onReload }: { error: unknown; onReload?: () => void }) {
  const session = useSession()

  if (!(error instanceof ApiRequestError)) {
    return (
      <Alert color="red" icon={<IconAlertTriangle size={18} />} title="Couldn't reach the server">
        Nothing was saved. Check your connection and try again.
      </Alert>
    )
  }
  if (error.status === 401) {
    return (
      <Alert color="yellow" icon={<IconAlertTriangle size={18} />} title="Your session has expired">
        <Stack gap="xs" align="flex-start">
          <Text size="sm">Nothing was saved. Sign in again and you'll come back to this page.</Text>
          <Button size="xs" onClick={() => session.signIn()}>
            Sign in
          </Button>
        </Stack>
      </Alert>
    )
  }
  const conflict = error.code === 'EVENT_STATE_CONFLICT'
  return (
    <Alert color="red" icon={<IconAlertTriangle size={18} />} title="Not saved">
      <Stack gap="xs" align="flex-start">
        <Text size="sm">
          {conflict ? 'This event was changed somewhere else (another tab?) since you opened it.' : error.message}
        </Text>
        <Group gap="sm">
          {conflict && onReload && (
            <Button size="xs" variant="light" color="red" onClick={onReload}>
              Reload the latest version
            </Button>
          )}
          {error.correlationId && (
            <Text size="xs" c="dimmed" ff="monospace">
              Reference: {error.correlationId}
            </Text>
          )}
        </Group>
      </Stack>
    </Alert>
  )
}
