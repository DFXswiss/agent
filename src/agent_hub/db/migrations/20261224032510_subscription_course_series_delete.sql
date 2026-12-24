-- 20261224032510_subscription_course_series_delete: the job removes the prepared series of a record with a sample of another owner
-- requires: 20261222130258_subscription_course
--
-- Option 3 of #2028: the job `subscriptions.prepare_courses` prepares the series of an own record only while the record
-- has no sample stored under another owner; once it has one, the job removes its series
-- (`agent_hub.subscriptions.prepared.DROP`, through the primary key) and the summary computes that record from its
-- samples. `20261222130258_subscription_course` granted the hub's role no DELETE on the table of the series.

GRANT DELETE ON hub.subscription_course_series TO {writer};
