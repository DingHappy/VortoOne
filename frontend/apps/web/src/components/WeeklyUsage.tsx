import type { WeeklyUsageRow } from "@vortoone/client";
import { useWeeklyUsage } from "@vortoone/client";
import { formatShortDate, formatUsd } from "@vortoone/client/lib/format";
import { Card, CardHeader, Chip, GroupHeading } from "@vortoone/ui";
import { useTranslation } from "react-i18next";
import { ErrorState, LoadingList } from "@/components/Loading";
import { useOrg } from "@/components/org-context";

function tokens(locale: string, zh: boolean, count: number) {
  if (zh && count >= 10_000) return `${new Intl.NumberFormat(locale, { maximumFractionDigits: 1 }).format(count / 10_000)} 万`;
  return new Intl.NumberFormat(locale, { notation: "compact", maximumFractionDigits: 1 }).format(count);
}

/**
 * 每周用量报告（ADR-038 第 5 节第 13 条）：本周各频道、各角色、各家引擎用了多少，频道上限，
 * 到点作废的订阅额度。token 含订阅席位；美元只算填了价格的按量付费。只给看得到金额的人。
 */
/** 只有日期的字符串按 UTC 零点解析，会在西边时区显示成前一天；取当天正午。 */
const day = (value: string) => `${value}T12:00:00Z`;

export function WeeklyUsageCard() {
  const { i18n } = useTranslation();
  const { org } = useOrg();
  const zh = i18n.language.toLowerCase().startsWith("zh");
  const week = useWeeklyUsage(org.id);
  const locale = i18n.language;
  const rows = (list: WeeklyUsageRow[], channel = false) =>
    list.map((row) => {
      const over = channel && row.limitUsd != null && row.costUsd >= row.limitUsd;
      return (
        <div key={row.id || "outside"} className="connector-row">
          <span className="connector-row__name">
            {channel && row.id ? `#${row.name}` : row.name}
            {over && (
              <>
                {" "}
                <Chip tone="waiting">{zh ? "到上限了" : "At limit"}</Chip>
              </>
            )}
          </span>
          <span className="connector-row__granted tabular">
            {tokens(locale, zh, row.tokens)} token
            {channel && row.sharePercent != null && ` · ${row.sharePercent}%`}
          </span>
          <span className="tabular">
            {row.costUsd > 0 ? `≈${formatUsd(locale, row.costUsd)}` : "—"}
            {channel && row.limitUsd != null && ` / ${formatUsd(locale, row.limitUsd)}`}
          </span>
        </div>
      );
    });
  return (
    <Card aria-labelledby="sec-weekly-usage">
      <CardHeader
        id="sec-weekly-usage"
        icon="chart"
        title={zh ? "本周用量" : "This week"}
        subtitle={
          zh
            ? "按频道、角色和引擎分：token 含订阅席位，金额只算填了价格的按量付费。每周一 9 点后会把上周的摘要推给你。"
            : "By channel, role and engine. Tokens include subscription seats; amounts only count priced pay-as-you-go use. Every Monday after 9:00 you get last week's summary."
        }
      />
      {week.isLoading && <LoadingList count={3} avatar={false} trailing />}
      {week.isError && !week.data && <ErrorState error={week.error} onRetry={() => void week.refetch()} />}
      {week.data && (
        <>
          <span className="small muted">
            {zh
              ? `${formatShortDate(locale, day(week.data.weekStart))}～${formatShortDate(locale, day(week.data.weekEnd))}：${tokens(locale, zh, week.data.totalTokens)} token，按量付费约 ${formatUsd(locale, week.data.totalUsd)}`
              : `${formatShortDate(locale, day(week.data.weekStart))} – ${formatShortDate(locale, day(week.data.weekEnd))}: ${tokens(locale, zh, week.data.totalTokens)} tokens, about ${formatUsd(locale, week.data.totalUsd)} pay-as-you-go`}
          </span>
          {week.data.totalTokens === 0 && week.data.channels.length === 0 ? (
            <span className="small muted">{zh ? "这周还没有用量。" : "No use this week yet."}</span>
          ) : (
            <>
              <GroupHeading level={4} title={zh ? "频道" : "Channels"} />
              <div>{rows(week.data.channels, true)}</div>
              <GroupHeading level={4} title={zh ? "角色" : "Roles"} />
              <div>{rows(week.data.roles)}</div>
              <GroupHeading level={4} title={zh ? "引擎" : "Engines"} />
              <div>{rows(week.data.engines)}</div>
            </>
          )}
          {week.data.expired.length > 0 && (
            <>
              <GroupHeading level={4} title={zh ? "到点作废的订阅额度" : "Subscription quota that expired unused"} />
              <div>
                {week.data.expired.map((item) => (
                  <div key={`${item.engine}-${item.resetAt}`} className="connector-row">
                    <span className="connector-row__name">
                      {item.name} {item.label}
                    </span>
                    <span className="connector-row__granted tabular">{formatShortDate(locale, item.resetAt)}</span>
                    <span className="tabular">{zh ? `剩 ${item.remainingPercent}%` : `${item.remainingPercent}% left`}</span>
                  </div>
                ))}
              </div>
            </>
          )}
        </>
      )}
    </Card>
  );
}
