/**
 * UiRequestCard.tsx — answer pi's `extension_ui_request` dialogs.
 *
 * pi extensions block on `select` / `confirm` / `input` / `editor` until the
 * client sends `extension_ui_response`.  This card is the client half: it sits
 * above the composer and sends the answer through `/api/pi/ui/respond`.
 */

import { useEffect, useState, type ReactNode } from 'react';
import { Card } from '@astryxdesign/core/Card';
import { HStack, VStack } from '@astryxdesign/core/Layout';
import { Text } from '@astryxdesign/core/Text';
import { Button } from '@astryxdesign/core/Button';
import { TextArea } from '@astryxdesign/core/TextArea';
import { t } from '../../i18n';
import type { PiUiRequest } from './types';

export function UiRequestCard({
  pending,
  onRespond,
}: {
  pending: PiUiRequest;
  onRespond: (answer: Record<string, unknown>) => void;
}): ReactNode {
  const [value, setValue] = useState(pending.placeholder || '');

  useEffect(() => {
    setValue(pending.placeholder || '');
  }, [pending.requestId, pending.placeholder]);

  const timeoutHint = pending.timeout
    ? <Text size="xsm" color="secondary">{t('pi.ui.timeout')}</Text>
    : null;

  let body: ReactNode = null;
  if (pending.method === 'confirm') {
    body = (
      <HStack gap={2}>
        <Button
          label={t('pi.ui.confirm')}
          variant="primary"
          onClick={() => onRespond({ confirmed: true })}
        />
        <Button
          label={t('pi.ui.cancel')}
          variant="secondary"
          onClick={() => onRespond({ cancelled: true })}
        />
      </HStack>
    );
  } else if (pending.method === 'select') {
    body = (
      <VStack gap={2}>
        <Text type="label" size="sm" weight="semibold">{t('pi.ui.select')}</Text>
        {(pending.options || []).map((option) => (
          <Button
            key={option}
            label={option}
            variant="secondary"
            onClick={() => onRespond({ value: option })}
          />
        ))}
        <Button
          label={t('pi.ui.cancel')}
          variant="ghost"
          onClick={() => onRespond({ cancelled: true })}
        />
      </VStack>
    );
  } else {
    const multiline = pending.method === 'editor';
    body = (
      <VStack gap={2}>
        <TextArea
          label={multiline ? t('pi.ui.editor') : t('pi.ui.input')}
          isLabelHidden
          value={value}
          onChange={setValue}
          rows={multiline ? 6 : 2}
          placeholder={pending.placeholder}
          width="100%"
        />
        <HStack gap={2}>
          <Button
            label={t('pi.ui.submit')}
            variant="primary"
            onClick={() => onRespond({ value })}
          />
          <Button
            label={t('pi.ui.cancel')}
            variant="secondary"
            onClick={() => onRespond({ cancelled: true })}
          />
        </HStack>
      </VStack>
    );
  }

  return (
    <Card padding={3}>
      <VStack gap={2}>
        <HStack justify="between" align="center">
          <Text type="label" weight="semibold">
            {pending.title || (pending.method === 'select' ? t('pi.ui.select') : t('pi.ui.title'))}
          </Text>
          <Text size="xsm" color="secondary">{pending.method}</Text>
        </HStack>
        {pending.message ? <Text size="sm">{pending.message}</Text> : null}
        {body}
        {timeoutHint}
      </VStack>
    </Card>
  );
}
