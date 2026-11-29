import { Button, Group, Modal, Stack, Text } from '@mantine/core'
import { notifications } from '@mantine/notifications'
import type { Event } from '../../api/catalogue'
import { formatEventDateTime } from '../../lib/datetime'
import { usePublishEvent } from './queries'
import { SaveErrorAlert } from './SaveErrorAlert'

/** Confirm, then publish a draft. Used from the form and from the table's row action. */
export function PublishDialog({ event, opened, onClose }: { event: Event; opened: boolean; onClose: () => void }) {
  const publish = usePublishEvent(event.eventId)
  const close = () => {
    publish.reset()
    onClose()
  }

  return (
    <Modal opened={opened} onClose={close} title="Publish this event?" centered>
      <Stack gap="md">
        <Text size="sm">
          <b>{event.title}</b> ({formatEventDateTime(event.startsAt)}) will appear on Browse for everyone.
          Capacity can't be changed after publishing.
        </Text>
        {publish.isError && <SaveErrorAlert error={publish.error} />}
        <Group justify="flex-end" gap="sm">
          <Button variant="default" onClick={close}>
            Cancel
          </Button>
          <Button
            loading={publish.isPending}
            onClick={() =>
              publish.mutate(undefined, {
                onSuccess: () => {
                  notifications.show({ color: 'teal', title: 'Published', message: `${event.title} is now on Browse.` })
                  close()
                },
              })
            }
          >
            Publish event
          </Button>
        </Group>
      </Stack>
    </Modal>
  )
}
