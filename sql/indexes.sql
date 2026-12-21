-- Q1: equality by parcel, output already ordered by id.
CREATE INDEX idx_events_parcel_id ON tracking_events(parcel_id, id);
-- Q3: equality prefix, descending order and early LIMIT.
CREATE INDEX idx_events_parcel_time ON tracking_events(parcel_id, event_time DESC, id DESC);
-- Q4: warehouse join and distinct parcel aggregation.
CREATE INDEX idx_events_warehouse_parcel ON tracking_events(warehouse_id, parcel_id);
-- Q5: event type equality followed by time range; id sort can remain.
CREATE INDEX idx_events_type_time ON tracking_events(event_type, event_time, id);
-- Q6: order for the partition, with parcel_id to cover output.
CREATE INDEX idx_events_warehouse_time ON tracking_events(warehouse_id, event_time DESC, id DESC, parcel_id);
-- Q2 returns ~82% of parcels. A separate status index is deliberately omitted.
