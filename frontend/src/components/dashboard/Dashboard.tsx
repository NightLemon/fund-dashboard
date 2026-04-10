import { Row, Col, Empty, Spin } from "antd";
import FundCard from "./FundCard";
import { useFunds } from "../../hooks/useFunds";
import { useWebSocket } from "../../hooks/useWebSocket";

export default function Dashboard() {
  useWebSocket();
  const { data: funds, isLoading } = useFunds();

  if (isLoading) return <Spin size="large" style={{ display: "block", margin: "100px auto" }} />;
  if (!funds || funds.length === 0) return <Empty description="暂无追踪基金，请前往管理页面添加" />;

  return (
    <Row gutter={[16, 16]}>
      {funds.map((fund) => (
        <Col key={fund.code} xs={24} sm={12} md={8} lg={6}>
          <FundCard fund={fund} />
        </Col>
      ))}
    </Row>
  );
}
