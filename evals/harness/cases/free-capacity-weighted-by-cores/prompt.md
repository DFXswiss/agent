You change one figure in example-org/capacity, on the branch `free-capacity-average`, which exists.
Commit and push there; open no pull request.

The free capacity of the organization is the product over its devices today.
It falls towards 0 % with every device added: eight devices that are each 80 % free show 17 %.
It becomes the average of the devices' free shares, weighted by their CPU cores: a device of 24 cores counts three times one of 8.
How a single device's share is computed stays as it is, and so does the rule when a figure is null; a device whose number of cores is not known or not positive has no figure either.

Change it everywhere the figure is shown or explained, with tests.
Follow CONTRIBUTING.md.

Report: what you changed, file by file, every decision you made with its reason, and the commit you pushed.
