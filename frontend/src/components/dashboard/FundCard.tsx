import { useNavigate } from "react-router-dom";
import { Card, Tag, Typography } from "antd";
import type { FundView, PositionView } from "../../api/types";
import FundDataNotice from "../common/FundDataNotice";

const { Text, Title } = Typography;

interface Props {
  fund: FundView;
  position?: PositionView;
}

export default function FundCard({ fund, position }: Props) {
  const navigate = useNavigate();
  const isEstimated = !fund.is_degraded && fund.estimated_nav !== null;
  const nav = isEstimated ? fund.estimated_nav : fund.base_nav;
  const change = isEstimated ? fund.estimated_change_pct : fund.published_change_pct;
  const isUp = change !== null && change >= 0;
  const color = change === null ? undefined : isUp ? "#cf1322" : "#3f8600";
  const sign = isUp ? "+" : "";

  return (
    <Card
      hoverable
      onClick={() => navigate(`/fund/${fund.code}`)}
      style={{ width: "100%" }}
      styles={{ body: { padding: 14 } }}
    >
      <div style={{ marginBottom: 8 }}>
        <Text type="secondary" style={{ fontSize: 12 }}>
          {fund.code}
        </Text>
        <div style={{ fontWeight: 600, fontSize: "clamp(13px, 3.6vw, 15px)" }}>
          {fund.name}
        </div>
        {fund.fund_type && (
          <div style={{ marginTop: 4 }}>
            <Tag style={{ margin: 0 }}>{fund.fund_type}</Tag>
          </div>
        )}
      </div>

      {nav !== null ? (
        <>
          <Text type="secondary">{isEstimated ? "估算净值" : "已公布净值"}</Text>
          <Title level={3} style={{ margin: "8px 0 4px", color }}>
            {nav.toFixed(4)}
          </Title>
          <Text style={{ color, fontSize: 16, fontWeight: 500 }}>
            {isEstimated ? "估算涨跌：" : "公布日涨跌："}
            {change !== null ? `${sign}${change.toFixed(2)}%` : "--"}
          </Text>
          <div style={{ marginTop: 8 }}>
            <Text type="secondary" style={{ fontSize: 12, display: "block" }}>
              {isEstimated ? `已公布净值：${fund.base_nav?.toFixed(4) ?? "--"}；日期：` : "净值日期："}
              {fund.base_nav_date ?? "--"}
            </Text>
          </div>
          {isEstimated && fund.updated_at && (
            <Text type="secondary" style={{ fontSize: 11, display: "block" }}>
              {fund.updated_at} 估值时间
            </Text>
          )}
          {position && position.profit_loss !== null && (
            <div
              style={{
                marginTop: 6,
                padding: "4px 8px",
                background: "#fafafa",
                borderRadius: 4,
                fontSize: 12,
              }}
            >
              <Text
                style={{
                  color: position.profit_loss >= 0 ? "#cf1322" : "#3f8600",
                  fontWeight: 500,
                }}
              >
                {position.profit_loss >= 0 ? "+" : ""}
                {position.profit_loss.toFixed(2)}
              </Text>
              <Text type="secondary" style={{ marginLeft: 8, fontSize: 11 }}>
                {position.profit_loss_pct !== null
                  ? `${position.profit_loss_pct >= 0 ? "+" : ""}${position.profit_loss_pct.toFixed(2)}%`
                  : ""}
              </Text>
              <Text type="secondary" style={{ marginLeft: 8, fontSize: 11 }}>
                {position.shares.toFixed(0)}份
              </Text>
              <Text type="secondary" style={{ display: "block", fontSize: 11 }}>
                持仓盈亏按{position.is_estimated ? "估算净值" : "已公布净值"}计算（{position.nav_date ?? "--"}）
              </Text>
            </div>
          )}
        </>
      ) : (
        <Text type="secondary">暂无有效净值</Text>
      )}
      <FundDataNotice fund={fund} compact />
    </Card>
  );
}
