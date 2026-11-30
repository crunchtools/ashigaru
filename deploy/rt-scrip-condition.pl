# Ashigaru Desk intake, RT scrip "Custom condition" (Condition: User Defined).
# True On Create, On Correspond and On Status Change, the three events the Desk takes.
my $txn  = $self->TransactionObj;
my $type = $txn->Type;
return 1 if $type eq 'Create' || $type eq 'Correspond' || $type eq 'Status';
return 1 if $type eq 'Set' && ($txn->Field || '') eq 'Status';
return 0;
