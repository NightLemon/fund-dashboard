import { useState } from "react";
import {
  Card,
  Table,
  Button,
  Modal,
  Form,
  InputNumber,
  Select,
  Spin,
  Empty,
  Statistic,
  Row,
  Col,
  Popconfirm,
  Typography,
  message,
  Space,
  Grid,
  Alert,
} from "antd";
import {
  PlusOutlined,
  EditOutlined,
  DeleteOutlined,
} from "@ant-design/icons";
import { DATA_SOURCE_LABELS, type PositionView } from "../../api/types";
import { errorMessage } from "../../api/validation";
import {
  usePortfolio,
  useAddPosition,
  useUpdatePosition,
  useRemovePosition,
} from "../../hooks/usePortfolio";
import { useFunds } from "../../hooks/useFunds";

const { Text } = Typography;
const { useBreakpoint } = Grid;

const plColor = (val: number | null) => {
  if (val === null) return undefined;
  return val >= 0 ? "#cf1322" : "#3f8600";
};

const plSign = (val: number | null) => {
  if (val === null) return "";
  return val >= 0 ? "+" : "";
};

export default function Portfolio() {
  const screens = useBreakpoint();
  const isMobile = !screens.md;

  const { data: portfolio, isLoading, error } = usePortfolio();
  const { data: funds, error: fundsError, isFetching } = useFunds();
  const addMut = useAddPosition();
  const updateMut = useUpdatePosition();
  const removeMut = useRemovePosition();

  const [addOpen, setAddOpen] = useState(false);
  const [editRecord, setEditRecord] = useState<PositionView | null>(null);
  const [addForm] = Form.useForm();
  const [editForm] = Form.useForm();

  const existingCodes = new Set(
    portfolio?.positions.map((p) => p.fund_code) ?? []
  );
  const availableFunds = funds?.filter((f) => !existingCodes.has(f.code)) ?? [];

  const handleAdd = async (values: {
    fund_code: string;
    shares: number;
    avg_cost: number;
  }) => {
    try {
      await addMut.mutateAsync(values);
      message.success("持仓已添加");
      setAddOpen(false);
      addForm.resetFields();
    } catch (error) {
      message.error(errorMessage(error));
    }
  };

  const handleEdit = async (values: { shares: number; avg_cost: number }) => {
    if (!editRecord) return;
    try {
      await updateMut.mutateAsync({
        fundCode: editRecord.fund_code,
        body: values,
      });
      message.success("持仓已更新");
      setEditRecord(null);
    } catch (error) {
      message.error(errorMessage(error));
    }
  };

  const handleDelete = async (code: string) => {
    try {
      await removeMut.mutateAsync(code);
      message.success("持仓已删除");
    } catch (error) {
      message.error(errorMessage(error));
    }
  };

  if (isLoading)
    return (
      <Spin size="large" style={{ display: "block", margin: "100px auto" }} />
    );

  const summary = portfolio;
  const positions = summary?.positions ?? [];

  if (error) return <Alert type="error" showIcon message="持仓加载失败" description={error.message} />;

  const renderNav = (p: PositionView) => (
    <div>
      {p.current_nav !== null ? p.current_nav.toFixed(4) : "--"}
      <Text type="secondary" style={{ display: "block", fontSize: 11 }}>
        {p.current_nav === null ? "净值不可用" : p.is_estimated ? "估算净值" : "已公布净值"}
        {p.nav_date && ` · ${p.nav_date}`}
      </Text>
      <Text type="secondary" style={{ display: "block", fontSize: 11 }}>
        {DATA_SOURCE_LABELS[p.nav_source]}
      </Text>
      {p.current_nav === null && <Text type="warning" style={{ fontSize: 11 }}>{p.data_message}</Text>}
    </div>
  );

  const columns = [
    { title: "基金代码", dataIndex: "fund_code", key: "fund_code", width: 90 },
    { title: "基金名称", dataIndex: "fund_name", key: "fund_name", ellipsis: true },
    {
      title: "份额",
      dataIndex: "shares",
      key: "shares",
      align: "right" as const,
      render: (v: number) => v.toFixed(2),
    },
    {
      title: "成本",
      dataIndex: "avg_cost",
      key: "avg_cost",
      align: "right" as const,
      render: (v: number) => v.toFixed(4),
    },
    {
      title: "成本金额",
      dataIndex: "cost_value",
      key: "cost_value",
      align: "right" as const,
      render: (v: number) => v.toFixed(2),
    },
    {
      title: "计价净值 / 日期",
      dataIndex: "current_nav",
      key: "current_nav",
      align: "right" as const,
      render: (_: number | null, p: PositionView) => renderNav(p),
    },
    {
      title: "参考市值",
      dataIndex: "current_value",
      key: "current_value",
      align: "right" as const,
      render: (v: number | null) => (v !== null ? v.toFixed(2) : "--"),
    },
    {
      title: "浮盈/亏",
      dataIndex: "profit_loss",
      key: "profit_loss",
      align: "right" as const,
      sorter: (a: PositionView, b: PositionView) =>
        (a.profit_loss ?? 0) - (b.profit_loss ?? 0),
      render: (v: number | null) =>
        v !== null ? (
          <Text style={{ color: plColor(v), fontWeight: 500 }}>
            {plSign(v)}
            {v.toFixed(2)}
          </Text>
        ) : (
          "--"
        ),
    },
    {
      title: "盈亏%",
      dataIndex: "profit_loss_pct",
      key: "profit_loss_pct",
      align: "right" as const,
      defaultSortOrder: "descend" as const,
      sorter: (a: PositionView, b: PositionView) =>
        (a.profit_loss_pct ?? 0) - (b.profit_loss_pct ?? 0),
      render: (v: number | null) =>
        v !== null ? (
          <Text style={{ color: plColor(v), fontWeight: 500 }}>
            {plSign(v)}
            {v.toFixed(2)}%
          </Text>
        ) : (
          "--"
        ),
    },
    {
      title: "操作",
      key: "action",
      width: 90,
      render: (_: unknown, record: PositionView) => (
        <Space size="small">
          <Button
            type="link"
            size="small"
            icon={<EditOutlined />}
            onClick={() => {
              setEditRecord(record);
              editForm.setFieldsValue({
                shares: record.shares,
                avg_cost: record.avg_cost,
              });
            }}
          />
          <Popconfirm
            title="确认删除此持仓？"
            onConfirm={() => handleDelete(record.fund_code)}
          >
            <Button type="link" size="small" danger icon={<DeleteOutlined />} />
          </Popconfirm>
        </Space>
      ),
    },
  ];

  const renderMobileCards = () => (
    <Space direction="vertical" size={12} style={{ width: "100%" }}>
      {positions.map((p) => (
        <Card key={p.fund_code} size="small" styles={{ body: { padding: 12 } }}>
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-start" }}>
            <div style={{ flex: 1, minWidth: 0 }}>
              <Text type="secondary" style={{ fontSize: 12 }}>{p.fund_code}</Text>
              <div style={{ fontWeight: 600, fontSize: 14 }}>{p.fund_name}</div>
            </div>
            <Space size="small">
              <Button
                type="link"
                size="small"
                icon={<EditOutlined />}
                onClick={() => {
                  setEditRecord(p);
                  editForm.setFieldsValue({ shares: p.shares, avg_cost: p.avg_cost });
                }}
              />
              <Popconfirm
                title="确认删除此持仓？"
                onConfirm={() => handleDelete(p.fund_code)}
              >
                <Button type="link" size="small" danger icon={<DeleteOutlined />} />
              </Popconfirm>
            </Space>
          </div>
          <Row gutter={[8, 8]} style={{ marginTop: 8 }}>
            <Col span={24}>
              <Text type="secondary" style={{ fontSize: 12 }}>计价净值 / 日期</Text>
              {renderNav(p)}
            </Col>
            <Col span={12}>
              <Text type="secondary" style={{ fontSize: 12 }}>份额</Text>
              <div>{p.shares.toFixed(2)}</div>
            </Col>
            <Col span={12}>
              <Text type="secondary" style={{ fontSize: 12 }}>成本</Text>
              <div>{p.avg_cost.toFixed(4)}</div>
            </Col>
            <Col span={12}>
              <Text type="secondary" style={{ fontSize: 12 }}>参考市值</Text>
              <div>{p.current_value !== null ? p.current_value.toFixed(2) : "--"}</div>
            </Col>
            <Col span={12}>
              <Text type="secondary" style={{ fontSize: 12 }}>成本金额</Text>
              <div>{p.cost_value.toFixed(2)}</div>
            </Col>
            <Col span={12}>
              <Text type="secondary" style={{ fontSize: 12 }}>浮盈/亏</Text>
              <div>
                {p.profit_loss !== null ? (
                  <Text style={{ color: plColor(p.profit_loss), fontWeight: 500 }}>
                    {plSign(p.profit_loss)}{p.profit_loss.toFixed(2)}
                  </Text>
                ) : "--"}
              </div>
            </Col>
            <Col span={12}>
              <Text type="secondary" style={{ fontSize: 12 }}>盈亏%</Text>
              <div>
                {p.profit_loss_pct !== null ? (
                  <Text style={{ color: plColor(p.profit_loss_pct), fontWeight: 500 }}>
                    {plSign(p.profit_loss_pct)}{p.profit_loss_pct.toFixed(2)}%
                  </Text>
                ) : "--"}
              </div>
            </Col>
          </Row>
        </Card>
      ))}
    </Space>
  );

  return (
    <div>
      {fundsError && <Alert style={{ marginBottom: 12 }} type="error" showIcon message="净值加载失败"
        description={fundsError.message} />}
      {isFetching && <Text type="secondary" style={{ display: "block", marginBottom: 8 }}>正在更新净值…</Text>}
      {!!summary?.missing_nav_codes.length && (
        <Alert style={{ marginBottom: 12 }} type="warning" showIcon message="持仓净值不完整"
          description={`以下基金缺少有效净值：${summary.missing_nav_codes.join("、")}。总市值、总盈亏及总收益率暂不计算，避免将部分市值与全部成本比较。`} />
      )}
      {summary?.uses_published_nav && (
        <Alert style={{ marginBottom: 12 }} type="info" showIcon message="部分或全部持仓按基金已公布净值计算，非实时市值"
          description="各基金净值日期可能不同，请以明细中的日期及来源为准；已公布日涨跌不是实时涨跌。" />
      )}
      <Row gutter={[12, 12]} style={{ marginBottom: 16 }}>
        <Col xs={12} sm={12} md={6}>
          <Card size={isMobile ? "small" : "default"}>
            <Statistic
              title="总参考市值"
              value={summary?.total_value ?? "--"}
              precision={2}
              suffix="元"
              valueStyle={{
                color: plColor(summary?.total_profit_loss ?? null) ?? "#000",
              }}
            />
          </Card>
        </Col>
        <Col xs={12} sm={12} md={6}>
          <Card size={isMobile ? "small" : "default"}>
            <Statistic title="总成本" value={summary?.total_cost ?? "--"} precision={2} suffix="元" />
          </Card>
        </Col>
        <Col xs={12} sm={12} md={6}>
          <Card size={isMobile ? "small" : "default"}>
            <Statistic
              title="总浮盈/亏"
              value={summary?.total_profit_loss ?? "--"}
              precision={2}
              prefix={plSign(summary?.total_profit_loss ?? null)}
              suffix="元"
              valueStyle={{
                color: plColor(summary?.total_profit_loss ?? null) ?? "#000",
              }}
            />
          </Card>
        </Col>
        <Col xs={12} sm={12} md={6}>
          <Card size={isMobile ? "small" : "default"}>
            <Statistic
              title="总收益率"
              value={summary?.total_profit_loss_pct ?? "--"}
              precision={2}
              prefix={plSign(summary?.total_profit_loss_pct ?? null)}
              suffix="%"
              valueStyle={{
                color: plColor(summary?.total_profit_loss_pct ?? null) ?? "#000",
              }}
            />
          </Card>
        </Col>
      </Row>

      <Card
        title="持仓明细"
        extra={
          <Button
            type="primary"
            icon={<PlusOutlined />}
            onClick={() => setAddOpen(true)}
            disabled={availableFunds.length === 0}
          >
            添加
          </Button>
        }
        styles={isMobile ? { body: { padding: 12 } } : undefined}
      >
        {positions.length > 0 ? (
          isMobile ? (
            renderMobileCards()
          ) : (
            <Table
              dataSource={positions}
              columns={columns}
              rowKey="fund_code"
              pagination={false}
              scroll={{ x: 900 }}
              size="middle"
            />
          )
        ) : (
          <Empty description="暂无持仓，点击上方按钮添加" />
        )}
      </Card>

      <Modal
        title="添加持仓"
        open={addOpen}
        onCancel={() => {
          setAddOpen(false);
          addForm.resetFields();
        }}
        footer={null}
        width="min(90vw, 480px)"
      >
        <Form form={addForm} onFinish={handleAdd} layout="vertical">
          <Form.Item
            name="fund_code"
            label="基金"
            rules={[{ required: true, message: "请选择基金" }]}
          >
            <Select
              showSearch
              placeholder="搜索已追踪的基金"
              optionFilterProp="label"
              options={availableFunds.map((f) => ({
                value: f.code,
                label: `${f.code} ${f.name}`,
              }))}
            />
          </Form.Item>
          <Form.Item
            name="shares"
            label="持有份额"
            rules={[{ required: true, message: "请输入份额" }]}
          >
            <InputNumber
              min={0.01}
              step={100}
              style={{ width: "100%" }}
              placeholder="如 10000"
            />
          </Form.Item>
          <Form.Item
            name="avg_cost"
            label="平均成本 (每份净值)"
            rules={[{ required: true, message: "请输入成本" }]}
          >
            <InputNumber
              min={0.0001}
              step={0.01}
              precision={4}
              style={{ width: "100%" }}
              placeholder="如 1.2000"
            />
          </Form.Item>
          <Form.Item>
            <Button type="primary" htmlType="submit" loading={addMut.isPending} block>
              确认添加
            </Button>
          </Form.Item>
        </Form>
      </Modal>

      <Modal
        title={`编辑持仓 - ${editRecord?.fund_name ?? ""}`}
        open={!!editRecord}
        onCancel={() => setEditRecord(null)}
        footer={null}
        width="min(90vw, 480px)"
      >
        <Form form={editForm} onFinish={handleEdit} layout="vertical">
          <Form.Item
            name="shares"
            label="持有份额"
            rules={[{ required: true, message: "请输入份额" }]}
          >
            <InputNumber min={0.01} step={100} style={{ width: "100%" }} />
          </Form.Item>
          <Form.Item
            name="avg_cost"
            label="平均成本 (每份净值)"
            rules={[{ required: true, message: "请输入成本" }]}
          >
            <InputNumber
              min={0.0001}
              step={0.01}
              precision={4}
              style={{ width: "100%" }}
            />
          </Form.Item>
          <Form.Item>
            <Button type="primary" htmlType="submit" loading={updateMut.isPending} block>
              确认修改
            </Button>
          </Form.Item>
        </Form>
      </Modal>
    </div>
  );
}
