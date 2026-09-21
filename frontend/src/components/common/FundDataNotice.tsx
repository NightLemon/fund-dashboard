import { Alert, Typography } from "antd";
import { DATA_SOURCE_LABELS, type FundView } from "../../api/types";

export default function FundDataNotice({ fund, compact = false }: { fund: FundView; compact?: boolean }) {
  const isIndexModel = fund.data_source === "tracking-index";
  const isHoldingsModel = fund.data_source === "holdings-model";
  const message = fund.data_source === "unavailable"
    ? "净值数据不可用" : "实时估值不可用，当前为已公布净值";
  return (
    <div style={{ marginTop: 8 }}>
      {fund.is_degraded && (compact ? (
        <Typography.Text type="warning" title={fund.data_message ?? undefined} style={{ display: "block", fontSize: 12 }}>
          {message}
        </Typography.Text>
      ) : (
        <Alert type={fund.data_source === "unavailable" ? "error" : "warning"} showIcon
          message={message} description={fund.data_message} style={{ marginBottom: 8 }} />
      ))}
      {compact && fund.data_source === "unavailable" && (
        <Typography.Text type="danger" style={{ display: "block", fontSize: 11 }}>
          {fund.data_message}
        </Typography.Text>
      )}
      {isIndexModel && fund.data_message && (compact ? (
        <Typography.Text type="secondary" title={fund.data_message} style={{ display: "block", fontSize: 11 }}>
          跟踪指数模型估值，仅供参考
        </Typography.Text>
      ) : (
        <Alert type="info" showIcon message="跟踪指数模型估值" description={fund.data_message}
          style={{ marginBottom: 8 }} />
      ))}
      {isHoldingsModel && fund.data_message && (compact ? (
        <Typography.Text type="secondary" title={fund.data_message} style={{ display: "block", fontSize: 11 }}>
          公开持仓模型估值，仅供参考
        </Typography.Text>
      ) : (
        <Alert type="info" showIcon message="公开持仓模型估值" description={fund.data_message}
          style={{ marginBottom: 8 }} />
      ))}
      <Typography.Text type="secondary" style={{ display: "block", fontSize: 11 }}>
        来源：{DATA_SOURCE_LABELS[fund.data_source]}
      </Typography.Text>
    </div>
  );
}
