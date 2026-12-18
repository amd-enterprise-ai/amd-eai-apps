# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

*** Settings ***
Documentation    Black-box executable specifications for the repairs a nightly makes before its health check.
Library          libraries/PreflightFix.py

Test Teardown    Clean Up Preflight Fix

Test Tags        cluster-environment-check    preflight-fix    e2e


*** Test Cases ***
A healthy cluster is left untouched
    [Tags]    smoke
    Given a test cluster with nothing to repair
    When the nightly repairs the cluster before its health check
    Then the cluster should not have been changed

Object storage that lost its leader gets one again
    Given object storage whose masters have lost their leader
    When the nightly repairs the cluster before its health check
    Then object storage should have a leader again
    And the log should say what was changed

Every GPU held outside a running nightly is released
    Given a team's tool holding a GPU outside any project
    And a nightly that is still running a model on GPUs
    When the nightly repairs the cluster before its health check
    Then no GPU should be held outside a running nightly
    And the running nightly's model should still hold its GPU
    And the log should say what was changed

GPUs a user project reserves are given up for the nightly
    Given a user project reserving GPUs while nothing runs in it
    And a nightly that is still running with GPUs reserved for its test project
    When the nightly repairs the cluster before its health check
    Then no user project should reserve a GPU
    And the running nightly's test project should keep its GPUs
    And the log should say what was changed

A project whose quota the nightly's quota window manages keeps its GPUs
    Given a user project reserving GPUs while nothing runs in it
    And the nightly's quota window managing that project
    When the nightly repairs the cluster before its health check
    Then the user project should still reserve its GPUs

GitHub runners the nightly scaled down are put back when its slot ends
    Given GitHub runners holding GPUs in their own project
    And a team's tool holding a GPU outside any project
    When the nightly repairs the cluster before its health check
    And the nightly's slot ends
    And the end of the slot puts the GitHub runners back
    Then the GitHub runners should be running again with their GPUs
    And nothing but the GitHub runners should have been put back
    And the log should name every GitHub runner put back

GitHub runners stay down while the nightly's slot still runs
    Given GitHub runners holding GPUs in their own project
    When the nightly repairs the cluster before its health check
    And the end of the slot puts the GitHub runners back
    Then the GitHub runners should still be down

GitHub runners are put back even when the nightly was cut off after the reset
    Given GitHub runners holding GPUs in their own project
    When the nightly repairs the cluster before its health check
    And the nightly is cut off
    And the nightly's slot ends
    And the end of the slot puts the GitHub runners back
    Then the GitHub runners should be running again with their GPUs

GitHub runners are not counted as put back when another workload took their autoscaler's name
    Given GitHub runners sized by their own autoscaler
    When the nightly repairs the cluster before its health check
    And the nightly's slot ends
    And another workload's autoscaler takes the name of the runners' autoscaler
    And the end of the slot puts the GitHub runners back
    Then putting the GitHub runners back should fail and name the other workload
    And what to put back should be kept for the next attempt
    And the other workload's autoscaler should be left as it was

An opted-in workload sharing a project with GitHub runners is put back with them
    Given GitHub runners holding GPUs in their own project
    And an opted-in developer workload sharing that project with its own GPU
    And an unopted workload in another user project
    When the nightly repairs the cluster before its health check
    And the nightly's slot ends
    And the post-slot restore runs
    Then both the GitHub runners and the opted-in developer workload should be running again with their project's full GPU quota
    And the unopted workload should still be down

An opted-in workload stays down while the nightly's slot still runs
    Given an opted-in developer workload holding a GPU in its own project
    When the nightly repairs the cluster before its health check
    And the post-slot restore runs
    Then the opted-in developer workload should still be down

A user project is emptied of everything running or waiting in it
    Given a user project serving a model and queueing a job
    When the nightly repairs the cluster before its health check
    Then nothing should run or wait in the user project
    And no GPU should be held outside a running nightly

A shared model cache refreshing itself is not reset
    Given a shared model cache refreshing itself in a user project
    When the nightly repairs the cluster before its health check
    Then the shared model cache should still be there

A one-off model download in a user project is reset
    Given a one-off model download in a user project
    When the nightly repairs the cluster before its health check
    Then the one-off model download should be gone

A GPU that cannot be released holds the run back
    Given a GPU holder whose controller keeps bringing it back
    When the nightly repairs the cluster and judges its health
    Then the run should be held back because of the workloads in the way

A finished nightly's leftovers are removed, project first
    Given a finished nightly that left its test project behind
    When the nightly repairs the cluster before its health check
    Then the finished nightly's test project should be gone
    And the queue configuration should be ready
    And the log should say what was changed

A finished nightly still holding GPUs that the cleanup cannot remove holds the run back
    Given a finished nightly whose test project still serves a model on GPUs
    And a platform the repair cannot sign in to
    When the nightly repairs the cluster and judges its health
    Then the run should be held back because of the leftovers
    And the finished nightly's GPUs should still be held

A running nightly's test project is never touched
    Given a nightly that is still running with its test project
    And a finished nightly that left its test project behind
    When the nightly repairs the cluster before its health check
    Then the finished nightly's test project should be gone
    And the running nightly's test project should still exist

Another cluster's project is never removed for a leftover of the same name
    Given a finished nightly that left only its namespace behind
    And another project of the same name on a different cluster
    When the nightly repairs the cluster before its health check
    Then the leftover namespace should be gone
    And the other cluster's project should still exist

A queue entry left without its namespace no longer fails the queue configuration
    Given a queue entry for a finished nightly whose namespace is gone
    When the nightly repairs the cluster before its health check
    Then the queue configuration should be ready

A finished nightly's project that outlived its namespace is removed
    Given a finished nightly whose test project outlived its namespace
    When the nightly repairs the cluster before its health check
    Then the finished nightly's orphaned project should be gone

A restore snapshot the cluster already matches stops blocking later runs
    Given an unverified restore snapshot of a finished nightly that the cluster already matches
    When the nightly repairs the cluster before its health check
    Then the restore snapshot should be gone

A restore snapshot the cluster does not match is kept for recovery
    Given an unverified restore snapshot of a finished nightly that the cluster does not match
    When the nightly repairs the cluster before its health check
    Then the restore snapshot should be kept
    And the repair should name the restore snapshot as left in place

A restore snapshot is kept while the services are still rolling out
    Given services that are still rolling out after a finished nightly's restore
    When the nightly repairs the cluster before its health check
    Then the restore snapshot should be kept
    And the repair should name the restore snapshot as left in place

A restore snapshot is kept until the deployer has checked the restored services
    Given services whose restore the deployer has not yet checked after a finished nightly
    When the nightly repairs the cluster before its health check
    Then the restore snapshot should be kept
    And the repair should name the restore snapshot as left in place

A restarted volume driver that does not come back holds the run back
    Given shared storage whose volume driver on another node is not replaced after a restart
    When the nightly repairs the cluster and judges its health
    Then the run should be held back because of shared storage

Shared storage whose volume driver stopped serving is restarted before the run
    Given shared storage whose volume driver on a node has stopped serving
    When the nightly repairs the cluster before its health check
    Then a new shared volume should mount again
    And the log should say what was changed

Shared storage that still cannot mount a new volume holds the run back
    Given shared storage that cannot mount a new volume for no known reason
    When the nightly repairs the cluster and judges its health
    Then the run should be held back because of shared storage
    And the cluster should be left as the repair found it

A finished nightly's crash-looping shared volume server is restarted
    Given a finished nightly whose shared volume server keeps crashing
    When the nightly repairs the cluster before its health check
    Then the finished nightly's volume server should be running again

Another workload's crash-looping shared volume server is left alone
    Given another workload whose shared volume server keeps crashing
    When the nightly repairs the cluster before its health check
    Then the cluster should not have been changed
    And the repair should name the other workload's volume as left in place

A leftover cleanup that cannot reach the platform holds the run back
    Given a finished nightly that left its test project behind
    And a platform the repair cannot sign in to
    When the nightly repairs the cluster and judges its health
    Then the run should be held back because of the leftovers
    And the finished nightly's test project should still exist

Nothing is repaired while another lane holds the cluster
    Given another nightly lane holding the cluster
    And object storage whose masters have lost their leader
    And a finished nightly that left its test project behind
    When the nightly repairs the cluster before its health check
    Then the cluster should not have been changed
    And the repair should name the other lane as left in place

Previewing the repairs changes nothing
    Given object storage whose masters have lost their leader
    And a finished nightly that left its test project behind
    When the operator previews the repairs
    Then the cluster should not have been changed
    And the repair should name the lost leader as left in place
    And the repair should name the leftovers as left in place
